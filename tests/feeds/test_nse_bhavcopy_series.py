"""NSE series that get a price for a held instrument: government securities as well as shares."""

from __future__ import annotations

import io
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.feeds.nse_bhavcopy import sync_nse_bhavcopy

# Central government (GS), state government (SG) and Treasury bill (TB) series. ISINs are samples.
GOVERNMENT_SECURITIES = [
    ("GS", "754GS2036", "IN0020220029"),
    ("SG", "722KA35", "IN1920240018"),
    ("TB", "91TB250327", "IN002026X342"),
]


def _bhav_zip(day: date, series: str, symbol: str, isin: str, close: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "BhavCopy_NSE_CM.csv",
            "TradDt,TckrSymb,SctySrs,ISIN,ClsPric,PrvsClsgPric\n"
            f"{day.isoformat()},{symbol},{series},{isin},{close},{close}\n",
        )
    return buf.getvalue()


@pytest.mark.parametrize(("series", "symbol", "isin"), GOVERNMENT_SECURITIES)
def test_held_government_security_is_priced_by_latest_sync_and_gap_fill(
    tmp_path: Path, series: str, symbol: str, isin: str
) -> None:
    gap_day, latest_day = date(2026, 12, 22), date(2026, 12, 23)
    db_path = tmp_path / "test.db"
    migrate(db_path, backup=False)
    conn = connect_rw(db_path)
    try:
        with write_tx(conn):
            account = conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, created_at) "
                "VALUES ('demat', 'Broker', 'D1', '2026-01-01T00:00:00+00:00')"
            ).lastrowid
            instrument = conn.execute(
                "INSERT INTO instruments (kind, isin, ticker, name, currency) "
                "VALUES ('equity', ?, ?, 'Sample government security', 'INR')",
                (isin, symbol),
            ).lastrowid
            conn.execute(
                "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, "
                "quantity, price, amount, fees, source_kind, dedup_key, created_at) "
                "VALUES ('BUY', ?, ?, '2026-12-01', '100', '100', '10000', '0', 'manual', 'h1', "
                "'2026-01-01T00:00:00+00:00')",
                (account, instrument),
            )

        files = {
            gap_day: _bhav_zip(gap_day, series, symbol, isin, "99.50"),
            latest_day: _bhav_zip(latest_day, series, symbol, isin, "99.75"),
        }

        def handler(request: httpx.Request) -> httpx.Response:
            for day, content in files.items():
                if day.strftime("%Y%m%d") in str(request.url):
                    return httpx.Response(200, content=content)
            return httpx.Response(404)

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            sync_nse_bhavcopy(conn, client, as_of=latest_day, gap_fill_days=1)

        prices = {
            row["as_of"]: Decimal(row["price"])
            for row in conn.execute(
                "SELECT as_of, price FROM prices WHERE instrument_id = ?", (instrument,)
            )
        }
        assert prices == {
            gap_day.isoformat(): Decimal("99.50"),
            latest_day.isoformat(): Decimal("99.75"),
        }
    finally:
        conn.close()
