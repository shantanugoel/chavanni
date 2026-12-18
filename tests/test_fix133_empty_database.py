"""Fix round of PR #133: what the real feeds write doesn't make a new installation "not empty"."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.feeds.amfi import sync_amfi_nav
from chavanni.core.feeds.nse_bhavcopy import sync_nse_bhavcopy
from chavanni.core.ingest.models import IngestionError
from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.ledger_export import export_ledger_archive
from test_fund_class_import_orders import AMFI_TEXT
from test_issue33_review_a import _cfg, _demo

BHAVCOPY = (
    "TradDt,TckrSymb,SctySrs,ISIN,ClsPric,PrvsClsgPric,FinInstrmNm\n"
    "2026-12-17,HDFCBANK,EQ,INE040A01034,1765.50,1750.00,HDFC BANK LTD\n"
)


def _archive(tmp_path: Path) -> bytes:
    conn = connect_rw(_demo(tmp_path, "src").db_path)
    try:
        return export_ledger_archive(conn)
    finally:
        conn.close()


def _after_the_first_feeds(tmp_path: Path) -> Config:
    cfg = _cfg(tmp_path, "fresh")
    conn = connect_rw(cfg.db_path)
    try:
        sync_amfi_nav(conn, raw_text=AMFI_TEXT)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("bhav.csv", BHAVCOPY)
        sync_nse_bhavcopy(conn, zip_bytes=buf.getvalue())
        kinds = dict(conn.execute("SELECT kind, count(*) FROM instruments GROUP BY kind"))
        assert kinds["mutual_fund"] and kinds["equity"]
        assert conn.execute(
            "SELECT count(*) FROM instruments WHERE metadata LIKE '%amfi_name%'"
        ).fetchone()[0]
    finally:
        conn.close()
    return cfg


def test_an_archive_is_accepted_after_the_first_feed_syncs(tmp_path: Path) -> None:
    archive = _archive(tmp_path)
    cfg = _after_the_first_feeds(tmp_path)
    conn = connect_rw(cfg.db_path)
    try:
        assert commit_import(conn, cfg, preview_import(conn, archive, "l.zip"), archive).inserted_events
    finally:
        conn.close()


@pytest.mark.parametrize(
    "entered",
    [
        "INSERT INTO nav_2018_01_31 (instrument_id, fmv, source) "
        "SELECT id, '100', 'user' FROM instruments WHERE kind = 'equity' LIMIT 1",
        "UPDATE instruments SET metadata = '{\"amfi_name\": \"X\", \"face_value\": \"5000\"}' "
        "WHERE kind = 'equity'",
    ],
)
def test_values_the_user_entered_are_never_replaced(tmp_path: Path, entered: str) -> None:
    archive = _archive(tmp_path)
    cfg = _after_the_first_feeds(tmp_path)
    conn = connect_rw(cfg.db_path)
    try:
        with write_tx(conn):
            assert conn.execute(entered).rowcount >= 1
        before = list(conn.iterdump())
        preview = preview_import(conn, archive, "l.zip")
        with pytest.raises(IngestionError, match="no user-entered or imported data"):
            commit_import(conn, cfg, preview, archive)
        assert list(conn.iterdump()) == before
    finally:
        conn.close()
