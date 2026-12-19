"""Batch 5 of issue #138 leftovers: account names, sample marker, refusal wording, conflicts.

All PANs, names and statements here are made up.
"""

from __future__ import annotations

import random
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

import test_import_undo_origins as undo
import test_issue40_column_mapping as t40
import test_issue153_manual_account_person as t153
from chavanni.core import clock
from chavanni.core.config import Config
from chavanni.core.data_mode import (
    SAMPLE_MARKER_CONTENT,
    SAMPLE_MARKER_FILENAME,
    DataModeError,
    ensure_sample_database,
)
from chavanni.core.db.connect import write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.pipeline import (
    commit_import,
    commit_reread_import,
    preview_import,
    reread_import_preview,
    reverse_import,
)

PAN = "ABCDE1234F"
OTHER_PAN = "QQQQQ1111Q"
HDFC = "INE040A01034"
ORIGIN = {"Origin": "https://localhost"}


@pytest.fixture(autouse=True)
def _pinned_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    fixed = datetime(2026, 12, 18, 6, 0, tzinfo=UTC)
    monkeypatch.setattr(clock, "now_utc", lambda: fixed)


# --------------------------------------------------------------------------------------
# Point 4: one account-name helper for the form, CSV and API
# --------------------------------------------------------------------------------------


def test_invisible_characters_in_account_names_are_removed_and_match_one_account(
    tmp_path: Path,
) -> None:
    cfg, conn = t153.setup(tmp_path)
    with t153.client_for(cfg, conn) as client:
        first = t153.manual(client)
        assert first.status_code == 200, first.text
        # Zero-width space/joiner, BOM, Hangul filler, variation selector and combining grapheme
        # joiner all disappear, so this is HOME-1.
        second = t153.manual(
            client,
            account_external_id="HOME\u200b-\u200d1\ufeff\u3164\ufe0f\u034f",
            trade_date="2026-04-11",
        )
        assert second.status_code == 200, second.text
        # A trailing tab is trimmed in the form as it is in a CSV cell.
        tabbed = t153.manual(
            client,
            account_external_id="HOME-1\t",
            trade_date="2026-04-12",
        )
        assert tabbed.status_code == 200, tabbed.text
        # The same rule applies in a Chavanni CSV: it finds the account and never makes a new one.
        raw = t153.chavanni(
            t153.equity_row("HOME\u200b-1\u3164\ufe0f\u034f", PAN, "4", "2026-04-13"),
        )
        t153.import_file(conn, cfg, raw, "invisible.csv", pan=PAN)
    accounts = t153.active_accounts(conn)
    assert len(accounts) == 1
    assert accounts[0][3] == "HOME-1"
    assert (
        first.json()["account_id"]
        == second.json()["account_id"]
        == tabbed.json()["account_id"]
        == accounts[0][0]
    )
    assert t153.units(conn, HDFC, PAN) == Decimal("34")
    conn.close()


def test_account_name_of_only_invisible_characters_is_refused(tmp_path: Path) -> None:
    cfg, conn = t153.setup(tmp_path)
    before = t153.counts(conn)
    with t153.client_for(cfg, conn) as client:
        refused = t153.manual(client, account_external_id="\u200b\u3164\ufe0f\u034f")
        assert refused.status_code == 400, refused.text
        detail = refused.json()["detail"]
        assert "account name" in detail.lower()
        assert "invisible" in detail.lower()
        assert t153.counts(conn) == before
    raw = t153.chavanni(t153.equity_row("\u200b\u3164", PAN, "4", "2026-04-12"))
    with pytest.raises(IngestionError) as exc:
        preview_import(conn, raw, "invisible-only.csv")
    msg = str(exc.value)
    assert "row 2" in msg and "invisible" in msg.lower()
    assert t153.counts(conn) == before
    conn.close()


def test_control_characters_in_account_names_are_refused_with_a_clear_message(
    tmp_path: Path,
) -> None:
    cfg, conn = t153.setup(tmp_path)
    before = t153.counts(conn)
    with t153.client_for(cfg, conn) as client:
        refused = t153.manual(client, account_external_id="HOME\x00-1")
        assert refused.status_code == 400, refused.text
        detail = refused.json()["detail"]
        assert "account name" in detail.lower()
        assert "control" in detail.lower()
    assert t153.counts(conn) == before
    # CSV refuses the row with its row number and the same clear message.
    raw = t153.chavanni(
        t153.equity_row("HOME\x00-1", PAN, "4", "2026-04-12"),
    )
    with pytest.raises(IngestionError) as exc:
        preview_import(conn, raw, "control.csv")
    msg = str(exc.value)
    assert "row 2" in msg
    assert "account name" in msg.lower() and "control" in msg.lower()
    assert t153.counts(conn) == before
    conn.close()


def test_mapped_imports_use_the_same_account_name_rule(tmp_path: Path) -> None:
    cfg, conn = t40.setup(tmp_path)
    t40.add_instrument(
        conn, kind="equity", isin=t40.REL, ticker="RELIANCE", name="Reliance Industries Ltd"
    )
    raw = t40.BROKER_CSV.encode()
    plan = t40.plan_file(conn, raw, "broker.csv")
    mapping = t40.unique_mapping(plan, kind="shares_etf", account_name="HOME\u200b-1")
    prev = t40.preview_mapped(conn, raw, "broker.csv", mapping)
    assert all(u.external_id == "HOME-1" for u in prev.accounts)
    tabbed = t40.unique_mapping(plan, kind="shares_etf", account_name="HOME-1\t")
    assert all(
        u.external_id == "HOME-1"
        for u in t40.preview_mapped(conn, raw, "broker.csv", tabbed).accounts
    )
    bad = t40.unique_mapping(plan, kind="shares_etf", account_name="HOME\x00-1")
    with pytest.raises(IngestionError) as exc:
        t40.preview_mapped(conn, raw, "broker.csv", bad)
    assert "account name" in str(exc.value).lower() and "control" in str(exc.value).lower()
    invisible = t40.unique_mapping(plan, kind="shares_etf", account_name="\u200b\u3164\ufe0f")
    with pytest.raises(IngestionError) as exc:
        t40.preview_mapped(conn, raw, "broker.csv", invisible)
    assert "account name" in str(exc.value).lower() and "invisible" in str(exc.value).lower()
    too_long = t40.unique_mapping(plan, kind="shares_etf", account_name="A" * 101)
    with pytest.raises(IngestionError) as exc:
        t40.preview_mapped(conn, raw, "broker.csv", too_long)
    assert "100" in str(exc.value)
    conn.close()


def test_too_long_account_name_is_refused_in_form_and_csv(tmp_path: Path) -> None:
    cfg, conn = t153.setup(tmp_path)
    with t153.client_for(cfg, conn) as client:
        ok = t153.manual(client, account_external_id="A" * 100)
        assert ok.status_code == 200, ok.text
        after_ok = t153.counts(conn)
        refused = t153.manual(
            client,
            account_external_id="A" * 101,
            trade_date="2026-04-11",
        )
        assert refused.status_code == 400, refused.text
        detail = refused.json()["detail"]
        assert "account name" in detail.lower()
        assert "100" in detail
        assert t153.counts(conn) == after_ok
    raw = t153.chavanni(t153.equity_row("B" * 101, PAN, "4", "2026-04-12"))
    with pytest.raises(IngestionError) as exc:
        preview_import(conn, raw, "long.csv")
    msg = str(exc.value)
    assert "row 2" in msg
    assert "account name" in msg.lower() and "100" in msg
    assert t153.counts(conn) == after_ok
    conn.close()


# --------------------------------------------------------------------------------------
# Point 8: empty or half-written marker files the app made itself
# --------------------------------------------------------------------------------------


@pytest.mark.parametrize("content", ["", SAMPLE_MARKER_CONTENT[:12]])
def test_sample_mode_rebuilds_over_an_empty_or_half_written_marker(
    tmp_path: Path, content: str
) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    sample_dir = cfg.data_dir / "sample"
    sample_dir.mkdir(parents=True)
    marker = sample_dir / SAMPLE_MARKER_FILENAME
    marker.write_text(content, encoding="ascii")

    rebuilt = ensure_sample_database(cfg, fresh=True)
    assert rebuilt.db_path.is_file()
    assert marker.read_text(encoding="utf-8") == SAMPLE_MARKER_CONTENT
    assert rebuilt.db_path.is_file()
    assert (sample_dir / "chavanni.db").is_file()


@pytest.mark.parametrize("content", ["", SAMPLE_MARKER_CONTENT[:12]])
def test_sample_mode_ignores_an_empty_or_half_written_leftover_temp(
    tmp_path: Path, content: str
) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    sample_dir = cfg.data_dir / "sample"
    sample_dir.mkdir(parents=True)
    leftover = sample_dir / f".{SAMPLE_MARKER_FILENAME}.12345.67890.tmp"
    leftover.write_text(content, encoding="ascii")

    rebuilt = ensure_sample_database(cfg, fresh=True)
    assert rebuilt.db_path.is_file()
    assert not leftover.exists()
    assert (sample_dir / SAMPLE_MARKER_FILENAME).read_text(encoding="utf-8") == SAMPLE_MARKER_CONTENT


def test_sample_mode_refuses_foreign_marker_and_temp_files_naming_the_file(
    tmp_path: Path,
) -> None:
    cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    sample_dir = cfg.data_dir / "sample"
    sample_dir.mkdir(parents=True)
    marker = sample_dir / SAMPLE_MARKER_FILENAME
    marker.write_text("not chavanni's marker\n", encoding="utf-8")

    with pytest.raises(DataModeError) as exc:
        ensure_sample_database(cfg, fresh=True)
    text = str(exc.value)
    assert str(marker) in text
    assert "was not created by Chavanni" not in text
    assert "can't tell" in text
    assert marker.read_text(encoding="utf-8") == "not chavanni's marker\n"
    marker.unlink()

    leftover = sample_dir / f".{SAMPLE_MARKER_FILENAME}.1.2.tmp"
    leftover.write_text("someone else's file\n", encoding="utf-8")
    with pytest.raises(DataModeError) as exc:
        ensure_sample_database(cfg, fresh=True)
    text = str(exc.value)
    assert str(leftover) in text
    assert "was not created by Chavanni" not in text
    assert "can't tell" in text
    assert leftover.read_text(encoding="utf-8") == "someone else's file\n"
    assert not marker.exists()


# --------------------------------------------------------------------------------------
# Point 10: refused PAN wording says whether the file named it or the user chose it
# --------------------------------------------------------------------------------------


def test_refused_pan_says_the_user_chose_it_when_it_came_from_the_picker(
    tmp_path: Path,
) -> None:
    cfg, conn = t153.setup(tmp_path)
    with write_tx(conn):
        conn.execute(
            "INSERT OR IGNORE INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Primary', 1, '2026-01-01')",
            (PAN,),
        )
        conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, "
            "owner_confirmed_at, status, created_at) VALUES "
            "('demat', 'Broker', '1208160012345678', ?, 'single', '2026-01-01', 'active', '2026-01-01')",
            (PAN,),
        )
    before = t153.counts(conn)
    raw = t153.chavanni(t153.equity_row("1208160012345678", "", "4", "2026-04-10"))
    prev = preview_import(conn, raw, "chosen.csv")
    key = next(u.account_key for u in prev.unconfirmed_accounts if u.external_id == "1208160012345678")
    with pytest.raises(IngestionError) as exc:
        preview_import(conn, raw, "chosen.csv", pan_confirmations={key: OTHER_PAN})
    assert t153.counts(conn) == before
    msg = str(exc.value)
    assert "belongs to PAN ******234F" in msg
    assert "you chose PAN ******111Q" in msg
    assert "the file names PAN" not in msg

    # The same through the API preview answer.
    with t153.client_for(cfg, conn) as client:
        first = client.post(
            "/api/imports/preview",
            files={"file": ("chosen.csv", raw, "text/csv")},
            headers=ORIGIN,
        )
        assert first.status_code == 200, first.text
        key = next(
            u["account_key"]
            for u in first.json()["unconfirmed_accounts"]
            if u["external_id"] == "1208160012345678"
        )
        import json

        refused = client.post(
            "/api/imports/preview",
            files={"file": ("chosen.csv", raw, "text/csv")},
            data={"pan_confirmations": json.dumps({key: OTHER_PAN})},
            headers=ORIGIN,
        )
        assert refused.status_code == 400, refused.text
        detail = refused.json()["detail"]
        assert "you chose PAN ******111Q" in detail["message"]
        assert "the file names PAN" not in detail["message"]
        assert t153.counts(conn) == before
    conn.close()


def test_refused_pan_still_says_the_file_names_it_when_the_file_named_it(
    tmp_path: Path,
) -> None:
    cfg, conn = t153.setup(tmp_path)
    with write_tx(conn):
        conn.execute(
            "INSERT OR IGNORE INTO pans (pan, label, is_primary, created_at) VALUES (?, 'Primary', 1, '2026-01-01')",
            (PAN,),
        )
        conn.execute(
            "INSERT INTO accounts (kind, institution, external_id, owner_pan, holding_pattern, "
            "owner_confirmed_at, status, created_at) VALUES "
            "('demat', 'Broker', '1208160012345678', ?, 'single', '2026-01-01', 'active', '2026-01-01')",
            (PAN,),
        )
    raw = t153.chavanni(t153.equity_row("1208160012345678", OTHER_PAN, "4", "2026-04-10"))
    prev = preview_import(conn, raw, "named.csv")
    assert any("the file names PAN ******111Q" in w for w in prev.warnings)
    assert all("you chose PAN" not in w for w in prev.warnings)
    with pytest.raises(IngestionError) as exc:
        commit_import(conn, cfg, prev, raw)
    msg = str(exc.value)
    assert "the file names PAN ******111Q" in msg
    assert "you chose PAN" not in msg
    conn.close()


# --------------------------------------------------------------------------------------
# Point 11: several new rows against several equal old rows
# --------------------------------------------------------------------------------------


def _buys(conn) -> list[Decimal]:
    return sorted(
        Decimal(r["quantity"])
        for r in conn.execute(
            "SELECT le.quantity FROM ledger_events le JOIN instruments i ON i.id = le.instrument_id "
            "WHERE i.isin IN (?, 'INE009A01039') AND le.event_type = 'BUY' AND le.event_type != 'REVERSAL' "
            "AND NOT EXISTS (SELECT 1 FROM ledger_events v WHERE v.event_type = 'REVERSAL' "
            "AND v.related_event_id = le.id)",
            (undo.INFY,),
        )
    )


def _old_two_buys() -> bytes:
    return undo.tradebook(
        b"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,10,1600.00,\n",
        b"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,10,1600.00,\n",
    )


def _new_two_buys() -> bytes:
    return undo.tradebook(
        b"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,11,1600.00,\n",
        b"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,11,1600.00,\n",
    )


def _preview(conn, raw: bytes, name: str, **kwargs):
    prev = preview_import(conn, raw, name, **kwargs)
    if prev.unconfirmed_accounts and not kwargs.get("pan_confirmations"):
        prev = preview_import(
            conn,
            raw,
            name,
            pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
            **kwargs,
        )
    return prev


def test_two_equal_old_buys_replaced_by_two_new_buys_names_each_old_row_and_gives_22(
    tmp_path: Path,
) -> None:
    cfg, conn = undo._setup_ledger(tmp_path)
    old_id = undo._import(conn, cfg, _old_two_buys(), "old.csv")
    old_rows = [
        int(r["id"])
        for r in conn.execute(
            "SELECT le.id FROM ledger_events le JOIN instruments i ON i.id = le.instrument_id "
            "WHERE i.isin = ? AND le.event_type = 'BUY'",
            (undo.INFY,),
        )
    ]
    assert len(old_rows) == 2
    new_raw = _new_two_buys()
    prev = _preview(conn, new_raw, "new.csv")
    conflicts = [d for d in prev.diff_events if d.status == "conflict"]
    assert len(conflicts) == 2
    named = [d.conflicting_event_id for d in conflicts]
    assert len(set(named)) == 2
    assert set(named) == set(old_rows)
    done = commit_import(
        conn,
        cfg,
        prev,
        new_raw,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        conflict_resolutions={d.row_index: "replace_existing" for d in conflicts},
    )
    assert _buys(conn) == [Decimal("11"), Decimal("11")]
    assert sum(_buys(conn)) == Decimal("22")
    # The old file is still live; undoing the new one puts both old rows back.
    reverse_import(conn, done.import_file_id)
    assert _buys(conn) == [Decimal("10"), Decimal("10")]
    assert _buys(conn) == [Decimal("10"), Decimal("10")]
    assert old_id
    # Re-importing the new file, then reading it again, still replaces the two rows.
    again = _preview(conn, new_raw, "new-again.csv")
    conflicts2 = [d for d in again.diff_events if d.status == "conflict"]
    assert len({d.conflicting_event_id for d in conflicts2}) == 2
    done2 = commit_import(
        conn,
        cfg,
        again,
        new_raw,
        pan_confirmations={u.account_key: PAN for u in again.unconfirmed_accounts},
        conflict_resolutions={d.row_index: "replace_existing" for d in conflicts2},
    )
    assert _buys(conn) == [Decimal("11"), Decimal("11")]
    reread_prev, saved, context = reread_import_preview(conn, cfg, done2.import_file_id)
    assert context.nothing_changes is True
    commit_reread_import(conn, cfg, reread_prev, saved, context)
    assert _buys(conn) == [Decimal("11"), Decimal("11")]
    reverse_import(conn, done2.import_file_id)
    assert _buys(conn) == [Decimal("10"), Decimal("10")]
    conn.close()


def test_extra_new_rows_beyond_the_old_rows_are_new(tmp_path: Path) -> None:
    cfg, conn = undo._setup_ledger(tmp_path)
    undo._import(conn, cfg, _old_two_buys(), "old.csv")
    old_rows = [
        int(r["id"])
        for r in conn.execute(
            "SELECT le.id FROM ledger_events le JOIN instruments i ON i.id = le.instrument_id "
            "WHERE i.isin = ? AND le.event_type = 'BUY' ORDER BY le.id",
            (undo.INFY,),
        )
    ]
    new_raw = undo.tradebook(
        b"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,11,1600.00,\n",
        b"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,11,1600.00,\n",
        b"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,11,1600.00,\n",
    )
    prev = _preview(conn, new_raw, "extra.csv")
    conflicts = [d for d in prev.diff_events if d.status == "conflict"]
    news = [d for d in prev.diff_events if d.status == "new"]
    assert len(conflicts) == 2 and len(news) == 1
    assert {d.conflicting_event_id for d in conflicts} == set(old_rows)
    # Replace the named rows: all three new rows are inserted (two replaced, one new), giving 33.
    done = commit_import(
        conn,
        cfg,
        prev,
        new_raw,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        conflict_resolutions={d.row_index: "replace_existing" for d in conflicts},
    )
    assert _buys(conn) == [Decimal("11"), Decimal("11"), Decimal("11")]
    reverse_import(conn, done.import_file_id)
    assert _buys(conn) == [Decimal("10"), Decimal("10")]
    # Skipping the questions still adds the extra (new) row.
    prev2 = _preview(conn, new_raw, "extra2.csv")
    conflicts2 = [d for d in prev2.diff_events if d.status == "conflict"]
    assert len(conflicts2) == 2
    commit_import(
        conn,
        cfg,
        prev2,
        new_raw,
        pan_confirmations={u.account_key: PAN for u in prev2.unconfirmed_accounts},
        conflict_resolutions={d.row_index: "skip" for d in conflicts2},
    )
    assert _buys(conn) == [Decimal("10"), Decimal("10"), Decimal("11")]
    conn.close()


def _replace_all(conn, cfg, raw: bytes, name: str):
    prev = _preview(conn, raw, name)
    conflicts = [d for d in prev.diff_events if d.status == "conflict"]
    done = commit_import(
        conn,
        cfg,
        prev,
        raw,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        conflict_resolutions={d.row_index: "replace_existing" for d in conflicts},
    )
    return prev, done


@pytest.mark.parametrize("order", [(10, 11, 11), (11, 11, 10)])
def test_duplicate_row_uses_the_old_copy_before_any_replace_question(
    tmp_path: Path, order: tuple[int, ...]
) -> None:
    cfg, conn = undo._setup_ledger(tmp_path)
    undo._import(conn, cfg, _old_two_buys(), "old.csv")
    raw = undo.tradebook(
        *[
            f"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,{qty},1600.00,\n".encode()
            for qty in order
        ]
    )
    prev, done = _replace_all(conn, cfg, raw, "new.csv")
    statuses = [d.status for d in prev.diff_events]
    assert statuses.count("duplicate") == 1
    assert statuses.count("conflict") == 1
    assert statuses.count("new") == 1
    assert sum(_buys(conn)) == Decimal("32")
    assert _buys(conn) == sorted(Decimal(str(x)) for x in order)
    reverse_import(conn, done.import_file_id)
    assert _buys(conn) == [Decimal("10"), Decimal("10")]
    conn.close()


def test_conflict_never_offers_an_old_row_the_file_confirms(tmp_path: Path) -> None:
    cfg, conn = undo._setup_ledger(tmp_path)
    old_raw = undo.tradebook(
        b"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,10,1600.00,\n",
        b"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,10,1600.00,\n",
        b"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,50,1600.00,\n",
    )
    undo._import(conn, cfg, old_raw, "old.csv")
    old_50 = int(
        conn.execute(
            "SELECT id FROM ledger_events WHERE event_type = 'BUY' AND quantity = '50'"
        ).fetchone()[0]
    )
    raw = undo.tradebook(
        b"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,50,1600.00,\n",
        b"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,11,1600.00,\n",
        b"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,11,1600.00,\n",
        b"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,11,1600.00,\n",
    )
    prev, done = _replace_all(conn, cfg, raw, "new.csv")
    conflicts = [d for d in prev.diff_events if d.status == "conflict"]
    assert len(conflicts) == 2
    assert all(d.conflicting_event_id != old_50 for d in conflicts)
    assert sum(_buys(conn)) == Decimal("83")
    reverse_import(conn, done.import_file_id)
    assert _buys(conn) == [Decimal("10"), Decimal("10"), Decimal("50")]
    conn.close()


def _answer_all(conn, cfg, raw: bytes, name: str, answer: str, **kwargs):
    prev = _preview(conn, raw, name, **kwargs)
    questions = {d.row_index: answer for d in prev.diff_events if d.status == "conflict"}
    if answer == "replace_existing":
        for d in prev.diff_events:
            if d.status == "conflict" and "Same trade is already in" in d.reason:
                questions[d.row_index] = "skip"
    commit_import(
        conn,
        cfg,
        prev,
        raw,
        pan_confirmations={u.account_key: PAN for u in prev.unconfirmed_accounts},
        conflict_resolutions=questions,
        **kwargs,
    )
    return prev


def _infy(*quantities: int, isin: str = "INE009A01021") -> bytes:
    return undo.tradebook(
        *[f"INFY,{isin},2025-01-10,NSE,EQ,buy,{q},1600.00,\n".encode() for q in quantities]
    )


@pytest.mark.parametrize(("answer", "units"), [("skip", "70"), ("replace_existing", "71")])
def test_corrected_row_asks_about_the_unused_old_row_beside_equal_ones(
    tmp_path: Path, answer: str, units: str
) -> None:
    cfg, conn = undo._setup_ledger(tmp_path)
    undo._import(conn, cfg, _infy(10, 10, 50), "old.csv")
    prev = _answer_all(conn, cfg, _infy(10, 10, 51), "new.csv", answer)
    assert [d.status for d in prev.diff_events] == ["duplicate", "duplicate", "conflict"]
    assert sum(_buys(conn)) == Decimal(units)
    conn.close()


@pytest.mark.parametrize("answer", ["skip", "replace_existing"])
@pytest.mark.parametrize("order", [(10, 10, 50), (50, 10, 10), (10, 50, 10)])
def test_same_trades_under_a_linked_new_isin_are_not_added_again(
    tmp_path: Path, order: tuple[int, ...], answer: str
) -> None:
    cfg, conn = undo._setup_ledger(tmp_path)
    undo._import(conn, cfg, _infy(10, 10, 50), "old.csv")
    old_id = int(
        conn.execute("SELECT id FROM instruments WHERE isin = 'INE009A01021'").fetchone()[0]
    )
    with write_tx(conn):
        new_id = int(
            conn.execute(
                "INSERT INTO instruments (kind, isin, name) VALUES ('equity', 'INE009A01039', 'INFY')"
            ).lastrowid
        )
        conn.execute(
            "INSERT INTO instrument_links (old_instrument_id, new_instrument_id, old_isin, "
            "new_isin, changed_on, source, created_at, moved_rows) VALUES "
            "(?, ?, 'INE009A01021', 'INE009A01039', '2025-06-02', 'manual', '2026-01-01', '{}')",
            (old_id, new_id),
        )
    prev = _answer_all(conn, cfg, _infy(*order, isin="INE009A01039"), "new.csv", answer)
    assert [d.status for d in prev.diff_events] == ["conflict"] * 3
    assert len({d.conflicting_event_id for d in prev.diff_events}) == 3
    assert sum(_buys(conn)) == Decimal("70")
    conn.close()


def _two_account_rows(*rows: tuple[str, int]) -> bytes:
    head = (
        "account,pan,institution,kind,isin,ticker,name,event_type,trade_date,quantity,price,"
        "amount,fees\n"
    )
    return (
        head
        + "".join(
            f"{acc},{PAN},Zerodha,equity,INE009A01021,INFY,INFY,BUY,2025-01-10,{q},1600,"
            f"{q * 1600},0\n"
            for acc, q in rows
        )
    ).encode()


@pytest.mark.parametrize(
    ("old", "new", "answer", "expected"),
    [
        # The corrected row of A names A's own row, never the equal one of B.
        ([("A", 50), ("B", 10)], [("A", 10)], "replace_existing", {"A": 10, "B": 10}),
        ([("A", 50), ("B", 10)], [("A", 10)], "skip", {"A": 50, "B": 10}),
        # A row of B can't use up the row of A that a later row corrects.
        (
            [("A", 10), ("A", 10), ("B", 50)],
            [("B", 10), ("A", 10), ("A", 13)],
            "skip",
            {"A": 20, "B": 50},
        ),
        (
            [("A", 10), ("A", 10), ("B", 10)],
            [("B", 10), ("B", 10), ("A", 10), ("A", 11)],
            "skip",
            # The file has one more equal row for B than the ledger, so that one is new.
            {"A": 20, "B": 20},
        ),
        (
            [("A", 10), ("A", 10), ("B", 50)],
            [("B", 10), ("A", 10), ("A", 13)],
            "replace_existing",
            {"A": 23, "B": 10},
        ),
    ],
)
def test_a_question_names_a_row_of_the_same_account_first(
    tmp_path: Path, old, new, answer: str, expected: dict[str, int]
) -> None:
    cfg, conn = undo._setup_ledger(tmp_path)
    undo._import(conn, cfg, _two_account_rows(*old), "old.csv")

    def units() -> dict[str, Decimal]:
        found: dict[str, Decimal] = {}
        for acc, quantity in conn.execute(
            "SELECT a.external_id, e.quantity FROM ledger_events e JOIN accounts a "
            "ON a.id = e.account_id WHERE e.event_type = 'BUY' AND NOT EXISTS (SELECT 1 FROM "
            "ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = e.id)"
        ):
            found[acc] = found.get(acc, Decimal(0)) + Decimal(quantity)
        return found

    before = units()
    assert before.keys() == expected.keys()
    _answer_all(conn, cfg, _two_account_rows(*new), "new.csv", answer)
    assert units() == expected
    conn.close()


def _two_account_rows(*rows: tuple[str, int]) -> bytes:
    head = (
        "account,pan,institution,kind,isin,ticker,name,event_type,trade_date,quantity,price,"
        "amount,fees\n"
    )
    return (
        head
        + "".join(
            f"{acc},{PAN},Zerodha,equity,INE009A01021,INFY,INFY,BUY,2025-01-10,{q},1600,"
            f"{q * 1600},0\n"
            for acc, q in rows
        )
    ).encode()


@pytest.mark.parametrize(
    ("old", "new", "answer", "expected"),
    [
        # The corrected row of A names A's own row, never the equal one of B.
        ([("A", 50), ("B", 10)], [("A", 10)], "replace_existing", {"A": 10, "B": 10}),
        ([("A", 50), ("B", 10)], [("A", 10)], "skip", {"A": 50, "B": 10}),
        # A row of B can't use up the row of A that a later row corrects.
        (
            [("A", 10), ("A", 10), ("B", 50)],
            [("B", 10), ("A", 10), ("A", 13)],
            "skip",
            {"A": 20, "B": 50},
        ),
        (
            [("A", 10), ("A", 10), ("B", 10)],
            [("B", 10), ("B", 10), ("A", 10), ("A", 11)],
            "skip",
            {"A": 20, "B": 10},
        ),
        (
            [("A", 10), ("A", 10), ("B", 50)],
            [("B", 10), ("A", 10), ("A", 13)],
            "replace_existing",
            {"A": 23, "B": 10},
        ),
    ],
)
def test_a_question_names_a_row_of_the_same_account_first(
    tmp_path: Path, old, new, answer: str, expected: dict[str, int]
) -> None:
    cfg, conn = undo._setup_ledger(tmp_path)
    undo._import(conn, cfg, _two_account_rows(*old), "old.csv")

    def units() -> dict[str, Decimal]:
        found: dict[str, Decimal] = {}
        for acc, quantity in conn.execute(
            "SELECT a.external_id, e.quantity FROM ledger_events e JOIN accounts a "
            "ON a.id = e.account_id WHERE e.event_type = 'BUY' AND NOT EXISTS (SELECT 1 FROM "
            "ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = e.id)"
        ):
            found[acc] = found.get(acc, Decimal(0)) + Decimal(quantity)
        return found

    before = units()
    assert before.keys() == expected.keys()
    _answer_all(conn, cfg, _two_account_rows(*new), "new.csv", answer)
    assert units() == expected
    conn.close()


def _two_account_rows(*rows: tuple[str, int]) -> bytes:
    head = (
        "account,pan,institution,kind,isin,ticker,name,event_type,trade_date,quantity,price,"
        "amount,fees\n"
    )
    return (
        head
        + "".join(
            f"{acc},{PAN},Zerodha,equity,INE009A01021,INFY,INFY,BUY,2025-01-10,{q},1600,"
            f"{q * 1600},0\n"
            for acc, q in rows
        )
    ).encode()


@pytest.mark.parametrize(
    ("old", "new", "answer", "expected"),
    [
        # The corrected row of A names A's own row, never the equal one of B.
        ([("A", 50), ("B", 10)], [("A", 10)], "replace_existing", {"A": 10, "B": 10}),
        ([("A", 50), ("B", 10)], [("A", 10)], "skip", {"A": 50, "B": 10}),
        # A row of B can't use up the row of A that a later row corrects.
        (
            [("A", 10), ("A", 10), ("B", 50)],
            [("B", 10), ("A", 10), ("A", 13)],
            "skip",
            {"A": 20, "B": 50},
        ),
        (
            [("A", 10), ("A", 10), ("B", 10)],
            [("B", 10), ("B", 10), ("A", 10), ("A", 11)],
            "skip",
            {"A": 20, "B": 10},
        ),
        (
            [("A", 10), ("A", 10), ("B", 50)],
            [("B", 10), ("A", 10), ("A", 13)],
            "replace_existing",
            {"A": 23, "B": 10},
        ),
    ],
)
def test_a_question_names_a_row_of_the_same_account_first(
    tmp_path: Path, old, new, answer: str, expected: dict[str, int]
) -> None:
    cfg, conn = undo._setup_ledger(tmp_path)
    undo._import(conn, cfg, _two_account_rows(*old), "old.csv")

    def units() -> dict[str, Decimal]:
        found: dict[str, Decimal] = {}
        for acc, quantity in conn.execute(
            "SELECT a.external_id, e.quantity FROM ledger_events e JOIN accounts a "
            "ON a.id = e.account_id WHERE e.event_type = 'BUY' AND NOT EXISTS (SELECT 1 FROM "
            "ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = e.id)"
        ):
            found[acc] = found.get(acc, Decimal(0)) + Decimal(quantity)
        return found

    before = units()
    assert before.keys() == expected.keys()
    _answer_all(conn, cfg, _two_account_rows(*new), "new.csv", answer)
    assert units() == expected
    conn.close()


def _two_account_rows(*rows: tuple[str, int]) -> bytes:
    head = (
        "account,pan,institution,kind,isin,ticker,name,event_type,trade_date,quantity,price,"
        "amount,fees\n"
    )
    return (
        head
        + "".join(
            f"{acc},{PAN},Zerodha,equity,INE009A01021,INFY,INFY,BUY,2025-01-10,{q},1600,"
            f"{q * 1600},0\n"
            for acc, q in rows
        )
    ).encode()


@pytest.mark.parametrize(
    ("old", "new", "answer", "expected"),
    [
        # The corrected row of A names A's own row, never the equal one of B.
        ([("A", 50), ("B", 10)], [("A", 10)], "replace_existing", {"A": 10, "B": 10}),
        ([("A", 50), ("B", 10)], [("A", 10)], "skip", {"A": 50, "B": 10}),
        # A row of B can't use up the row of A that a later row corrects.
        (
            [("A", 10), ("A", 10), ("B", 50)],
            [("B", 10), ("A", 10), ("A", 13)],
            "skip",
            {"A": 20, "B": 50},
        ),
        (
            [("A", 10), ("A", 10), ("B", 10)],
            [("B", 10), ("B", 10), ("A", 10), ("A", 11)],
            "skip",
            {"A": 20, "B": 10},
        ),
        (
            [("A", 10), ("A", 10), ("B", 50)],
            [("B", 10), ("A", 10), ("A", 13)],
            "replace_existing",
            {"A": 23, "B": 10},
        ),
    ],
)
def test_a_question_names_a_row_of_the_same_account_first(
    tmp_path: Path, old, new, answer: str, expected: dict[str, int]
) -> None:
    cfg, conn = undo._setup_ledger(tmp_path)
    undo._import(conn, cfg, _two_account_rows(*old), "old.csv")

    def units() -> dict[str, Decimal]:
        found: dict[str, Decimal] = {}
        for acc, quantity in conn.execute(
            "SELECT a.external_id, e.quantity FROM ledger_events e JOIN accounts a "
            "ON a.id = e.account_id WHERE e.event_type = 'BUY' AND NOT EXISTS (SELECT 1 FROM "
            "ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = e.id)"
        ):
            found[acc] = found.get(acc, Decimal(0)) + Decimal(quantity)
        return found

    before = units()
    assert before.keys() == expected.keys()
    _answer_all(conn, cfg, _two_account_rows(*new), "new.csv", answer)
    assert units() == expected
    conn.close()


def _two_account_rows(*rows: tuple[str, int]) -> bytes:
    head = (
        "account,pan,institution,kind,isin,ticker,name,event_type,trade_date,quantity,price,"
        "amount,fees\n"
    )
    return (
        head
        + "".join(
            f"{acc},{PAN},Zerodha,equity,INE009A01021,INFY,INFY,BUY,2025-01-10,{q},1600,"
            f"{q * 1600},0\n"
            for acc, q in rows
        )
    ).encode()


@pytest.mark.parametrize(
    ("old", "new", "answer", "expected"),
    [
        # The corrected row of A names A's own row, never the equal one of B.
        ([("A", 50), ("B", 10)], [("A", 10)], "replace_existing", {"A": 10, "B": 10}),
        ([("A", 50), ("B", 10)], [("A", 10)], "skip", {"A": 50, "B": 10}),
        # A row of B can't use up the row of A that a later row corrects.
        (
            [("A", 10), ("A", 10), ("B", 50)],
            [("B", 10), ("A", 10), ("A", 13)],
            "skip",
            {"A": 20, "B": 50},
        ),
        (
            [("A", 10), ("A", 10), ("B", 10)],
            [("B", 10), ("B", 10), ("A", 10), ("A", 11)],
            "skip",
            {"A": 20, "B": 10},
        ),
        (
            [("A", 10), ("A", 10), ("B", 50)],
            [("B", 10), ("A", 10), ("A", 13)],
            "replace_existing",
            {"A": 23, "B": 10},
        ),
    ],
)
def test_a_question_names_a_row_of_the_same_account_first(
    tmp_path: Path, old, new, answer: str, expected: dict[str, int]
) -> None:
    cfg, conn = undo._setup_ledger(tmp_path)
    undo._import(conn, cfg, _two_account_rows(*old), "old.csv")

    def units() -> dict[str, Decimal]:
        found: dict[str, Decimal] = {}
        for acc, quantity in conn.execute(
            "SELECT a.external_id, e.quantity FROM ledger_events e JOIN accounts a "
            "ON a.id = e.account_id WHERE e.event_type = 'BUY' AND NOT EXISTS (SELECT 1 FROM "
            "ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = e.id)"
        ):
            found[acc] = found.get(acc, Decimal(0)) + Decimal(quantity)
        return found

    before = units()
    assert before.keys() == expected.keys()
    _answer_all(conn, cfg, _two_account_rows(*new), "new.csv", answer)
    assert units() == expected
    conn.close()


def _two_account_rows(*rows: tuple[str, int]) -> bytes:
    head = (
        "account,pan,institution,kind,isin,ticker,name,event_type,trade_date,quantity,price,"
        "amount,fees\n"
    )
    return (
        head
        + "".join(
            f"{acc},{PAN},Zerodha,equity,INE009A01021,INFY,INFY,BUY,2025-01-10,{q},1600,"
            f"{q * 1600},0\n"
            for acc, q in rows
        )
    ).encode()


@pytest.mark.parametrize(
    ("old", "new", "answer", "expected"),
    [
        # The corrected row of A names A's own row, never the equal one of B.
        ([("A", 50), ("B", 10)], [("A", 10)], "replace_existing", {"A": 10, "B": 10}),
        ([("A", 50), ("B", 10)], [("A", 10)], "skip", {"A": 50, "B": 10}),
        # A row of B can't use up the row of A that a later row corrects.
        (
            [("A", 10), ("A", 10), ("B", 50)],
            [("B", 10), ("A", 10), ("A", 13)],
            "skip",
            {"A": 20, "B": 50},
        ),
        (
            [("A", 10), ("A", 10), ("B", 10)],
            [("B", 10), ("B", 10), ("A", 10), ("A", 11)],
            "skip",
            {"A": 20, "B": 10},
        ),
        (
            [("A", 10), ("A", 10), ("B", 50)],
            [("B", 10), ("A", 10), ("A", 13)],
            "replace_existing",
            {"A": 23, "B": 10},
        ),
    ],
)
def test_a_question_names_a_row_of_the_same_account_first(
    tmp_path: Path, old, new, answer: str, expected: dict[str, int]
) -> None:
    cfg, conn = undo._setup_ledger(tmp_path)
    undo._import(conn, cfg, _two_account_rows(*old), "old.csv")

    def units() -> dict[str, Decimal]:
        found: dict[str, Decimal] = {}
        for acc, quantity in conn.execute(
            "SELECT a.external_id, e.quantity FROM ledger_events e JOIN accounts a "
            "ON a.id = e.account_id WHERE e.event_type = 'BUY' AND NOT EXISTS (SELECT 1 FROM "
            "ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = e.id)"
        ):
            found[acc] = found.get(acc, Decimal(0)) + Decimal(quantity)
        return found

    before = units()
    assert before.keys() == expected.keys()
    _answer_all(conn, cfg, _two_account_rows(*new), "new.csv", answer)
    assert units() == expected
    conn.close()


def _two_account_rows(*rows: tuple[str, int]) -> bytes:
    head = (
        "account,pan,institution,kind,isin,ticker,name,event_type,trade_date,quantity,price,"
        "amount,fees\n"
    )
    return (
        head
        + "".join(
            f"{acc},{PAN},Zerodha,equity,INE009A01021,INFY,INFY,BUY,2025-01-10,{q},1600,"
            f"{q * 1600},0\n"
            for acc, q in rows
        )
    ).encode()


@pytest.mark.parametrize(
    ("old", "new", "answer", "expected"),
    [
        # The corrected row of A names A's own row, never the equal one of B.
        ([("A", 50), ("B", 10)], [("A", 10)], "replace_existing", {"A": 10, "B": 10}),
        ([("A", 50), ("B", 10)], [("A", 10)], "skip", {"A": 50, "B": 10}),
        # A row of B can't use up the row of A that a later row corrects.
        (
            [("A", 10), ("A", 10), ("B", 50)],
            [("B", 10), ("A", 10), ("A", 13)],
            "skip",
            {"A": 20, "B": 50},
        ),
        (
            [("A", 10), ("A", 10), ("B", 10)],
            [("B", 10), ("B", 10), ("A", 10), ("A", 11)],
            "skip",
            {"A": 20, "B": 10},
        ),
        (
            [("A", 10), ("A", 10), ("B", 50)],
            [("B", 10), ("A", 10), ("A", 13)],
            "replace_existing",
            {"A": 23, "B": 10},
        ),
    ],
)
def test_a_question_names_a_row_of_the_same_account_first(
    tmp_path: Path, old, new, answer: str, expected: dict[str, int]
) -> None:
    cfg, conn = undo._setup_ledger(tmp_path)
    undo._import(conn, cfg, _two_account_rows(*old), "old.csv")

    def units() -> dict[str, Decimal]:
        found: dict[str, Decimal] = {}
        for acc, quantity in conn.execute(
            "SELECT a.external_id, e.quantity FROM ledger_events e JOIN accounts a "
            "ON a.id = e.account_id WHERE e.event_type = 'BUY' AND NOT EXISTS (SELECT 1 FROM "
            "ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = e.id)"
        ):
            found[acc] = found.get(acc, Decimal(0)) + Decimal(quantity)
        return found

    before = units()
    assert before.keys() == expected.keys()
    _answer_all(conn, cfg, _two_account_rows(*new), "new.csv", answer)
    assert units() == expected
    conn.close()


def _two_account_rows(*rows: tuple[str, int]) -> bytes:
    head = (
        "account,pan,institution,kind,isin,ticker,name,event_type,trade_date,quantity,price,"
        "amount,fees\n"
    )
    return (
        head
        + "".join(
            f"{acc},{PAN},Zerodha,equity,INE009A01021,INFY,INFY,BUY,2025-01-10,{q},1600,"
            f"{q * 1600},0\n"
            for acc, q in rows
        )
    ).encode()


@pytest.mark.parametrize(
    ("old", "new", "answer", "expected"),
    [
        # The corrected row of A names A's own row, never the equal one of B.
        ([("A", 50), ("B", 10)], [("A", 10)], "replace_existing", {"A": 10, "B": 10}),
        ([("A", 50), ("B", 10)], [("A", 10)], "skip", {"A": 50, "B": 10}),
        # A row of B can't use up the row of A that a later row corrects.
        (
            [("A", 10), ("A", 10), ("B", 50)],
            [("B", 10), ("A", 10), ("A", 13)],
            "skip",
            {"A": 20, "B": 50},
        ),
        (
            [("A", 10), ("A", 10), ("B", 10)],
            [("B", 10), ("B", 10), ("A", 10), ("A", 11)],
            "skip",
            {"A": 20, "B": 10},
        ),
        (
            [("A", 10), ("A", 10), ("B", 50)],
            [("B", 10), ("A", 10), ("A", 13)],
            "replace_existing",
            {"A": 23, "B": 10},
        ),
    ],
)
def test_a_question_names_a_row_of_the_same_account_first(
    tmp_path: Path, old, new, answer: str, expected: dict[str, int]
) -> None:
    cfg, conn = undo._setup_ledger(tmp_path)
    undo._import(conn, cfg, _two_account_rows(*old), "old.csv")

    def units() -> dict[str, Decimal]:
        found: dict[str, Decimal] = {}
        for acc, quantity in conn.execute(
            "SELECT a.external_id, e.quantity FROM ledger_events e JOIN accounts a "
            "ON a.id = e.account_id WHERE e.event_type = 'BUY' AND NOT EXISTS (SELECT 1 FROM "
            "ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = e.id)"
        ):
            found[acc] = found.get(acc, Decimal(0)) + Decimal(quantity)
        return found

    before = units()
    assert before.keys() == expected.keys()
    _answer_all(conn, cfg, _two_account_rows(*new), "new.csv", answer)
    assert units() == expected
    conn.close()


def _two_account_rows(*rows: tuple[str, int]) -> bytes:
    head = (
        "account,pan,institution,kind,isin,ticker,name,event_type,trade_date,quantity,price,"
        "amount,fees\n"
    )
    return (
        head
        + "".join(
            f"{acc},{PAN},Zerodha,equity,INE009A01021,INFY,INFY,BUY,2025-01-10,{q},1600,"
            f"{q * 1600},0\n"
            for acc, q in rows
        )
    ).encode()


@pytest.mark.parametrize(
    ("old", "new", "answer", "expected"),
    [
        # The corrected row of A names A's own row, never the equal one of B.
        ([("A", 50), ("B", 10)], [("A", 10)], "replace_existing", {"A": 10, "B": 10}),
        ([("A", 50), ("B", 10)], [("A", 10)], "skip", {"A": 50, "B": 10}),
        # A row of B can't use up the row of A that a later row corrects.
        (
            [("A", 10), ("A", 10), ("B", 50)],
            [("B", 10), ("A", 10), ("A", 13)],
            "skip",
            {"A": 20, "B": 50},
        ),
        (
            [("A", 10), ("A", 10), ("B", 10)],
            [("B", 10), ("B", 10), ("A", 10), ("A", 11)],
            "skip",
            {"A": 20, "B": 10},
        ),
        (
            [("A", 10), ("A", 10), ("B", 50)],
            [("B", 10), ("A", 10), ("A", 13)],
            "replace_existing",
            {"A": 23, "B": 10},
        ),
    ],
)
def test_a_question_names_a_row_of_the_same_account_first(
    tmp_path: Path, old, new, answer: str, expected: dict[str, int]
) -> None:
    cfg, conn = undo._setup_ledger(tmp_path)
    undo._import(conn, cfg, _two_account_rows(*old), "old.csv")

    def units() -> dict[str, Decimal]:
        found: dict[str, Decimal] = {}
        for acc, quantity in conn.execute(
            "SELECT a.external_id, e.quantity FROM ledger_events e JOIN accounts a "
            "ON a.id = e.account_id WHERE e.event_type = 'BUY' AND NOT EXISTS (SELECT 1 FROM "
            "ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = e.id)"
        ):
            found[acc] = found.get(acc, Decimal(0)) + Decimal(quantity)
        return found

    before = units()
    assert before.keys() == expected.keys()
    _answer_all(conn, cfg, _two_account_rows(*new), "new.csv", answer)
    assert units() == expected
    conn.close()


@pytest.mark.parametrize("order", [(10, 11, 11), (11, 11, 10)])
def test_row_confirmed_by_a_file_of_another_type_is_not_replaced(
    tmp_path: Path, order: tuple[int, ...]
) -> None:
    cfg, conn = undo._setup_ledger(tmp_path)
    head = (
        "account,pan,institution,kind,isin,ticker,name,event_type,trade_date,quantity,price,"
        "amount,fees\n"
    )
    row = f"HOME-1,{PAN},Zerodha,equity,INE009A01021,INFY,INFY,BUY,2025-01-10,10,1600,16000,0\n"
    undo._import(conn, cfg, (head + row * 2).encode(), "old.csv")
    (account,) = conn.execute("SELECT id FROM accounts WHERE external_id = 'HOME-1'").fetchone()
    raw = _infy(*order)
    (key,) = {d.account_key for d in _preview(conn, raw, "new.csv").diff_events}
    prev = _answer_all(
        conn, cfg, raw, "new.csv", "replace_existing", account_overrides={key: int(account)}
    )
    assert sum("Same trade is already in" in d.reason for d in prev.diff_events) == 1
    assert _buys(conn) == sorted(Decimal(q) for q in order)
    conn.close()


def test_random_equal_or_confirmed_old_rows_replace_to_file_units(tmp_path: Path) -> None:
    rng = random.Random(138005)
    for case in range(16):
        cfg, conn = undo._setup_ledger(tmp_path / f"case{case}")
        old_count = rng.randint(1, 4)
        equal_case = rng.random() < 0.5
        if equal_case:
            old_quantities = [rng.choice([10, 12, 50])] * old_count
        else:
            old_quantities = [rng.choice([10, 12, 50]) for _ in range(old_count)]
        old_raw = undo.tradebook(
            *[
                f"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,{qty},1600.00,\n".encode()
                for qty in old_quantities
            ]
        )
        undo._import(conn, cfg, old_raw, "old.csv")
        if equal_case:
            base = old_quantities[0]
            new_quantities = [
                rng.choice([base, base + 1, base + 2])
                for _ in range(rng.randint(old_count, old_count + 3))
            ]
        else:
            new_quantities = list(old_quantities) + [
                rng.choice([10, 12, 50, 11, 13])
                for _ in range(rng.randint(0, 3))
            ]
            rng.shuffle(new_quantities)
        new_raw = (
            undo.tradebook(
                *[
                    f"INFY,INE009A01021,2025-01-10,NSE,EQ,buy,{qty},1600.00,\n".encode()
                    for qty in new_quantities
                ]
            )
            + b"\n"
        )
        prev, done = _replace_all(conn, cfg, new_raw, "new.csv")
        expected = sum(Decimal(str(qty)) for qty in new_quantities)
        assert sum(_buys(conn)) == expected, (
            case,
            old_quantities,
            new_quantities,
            [d.status for d in prev.diff_events],
        )
        reverse_import(conn, done.import_file_id)
        assert _buys(conn) == sorted(Decimal(str(qty)) for qty in old_quantities)
        conn.close()


def test_cli_import_preview_shows_the_extra_new_row_and_two_conflicts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg, conn = t153.setup(tmp_path)
    row = t153.equity_row(
        "HOME-1", PAN, "10", "2026-04-10", isin=undo.INFY, ticker="INFY", name="Infosys Ltd"
    )
    t153.import_file(conn, cfg, t153.chavanni(row, row), "old.csv", pan=PAN)
    new_row = t153.equity_row(
        "HOME-1", PAN, "11", "2026-04-10", isin=undo.INFY, ticker="INFY", name="Infosys Ltd"
    )
    new_raw = t153.chavanni(new_row, new_row, new_row)
    csv_path = tmp_path / "new.csv"
    csv_path.write_bytes(new_raw)
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(cfg.data_dir))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(cfg.config_dir))
    from chavanni.cli.main import main as cli_main

    cli_main(["import", str(csv_path)])
    out = capsys.readouterr().out
    assert "+1 new" in out and "!2 conflict" in out
    conn.close()
