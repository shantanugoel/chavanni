"""Prepare a browser-test dataset in a single Python process and print its initial session id."""

from __future__ import annotations

import argparse
import sqlite3
from datetime import timedelta
from pathlib import Path

from chavanni.core.clock import today_ist
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.db.migrate import migrate
from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.scheduler import SCHEDULED_JOBS, scheduler_setting_keys
from chavanni.core.seed_demo import seed_demo_data
from chavanni.core.settings import set_app_settings
from chavanni.web.auth import create_session


def _import_csv(conn: sqlite3.Connection, cfg: Config, csv_path: Path) -> None:
    raw = csv_path.read_bytes()
    preview = preview_import(conn, raw, csv_path.name)
    confirmations = {
        u.account_key: u.detected_pan
        for u in preview.unconfirmed_accounts
        if u.detected_pan and not u.is_secondary_joint_copy
    }
    commit_import(conn, cfg, preview, raw, pan_confirmations=confirmations)


def _seed_prices(conn: sqlite3.Connection, price_specs: list[str]) -> None:
    today = today_ist()
    for spec in price_specs:
        ticker, prices = spec.split("=", 1)
        row = conn.execute("SELECT id FROM instruments WHERE ticker = ?", (ticker,)).fetchone()
        if row is None:
            raise SystemExit(f"Instrument {ticker} was not imported")
        for days_ago, price in enumerate(reversed(prices.split(","))):
            conn.execute(
                """
                INSERT OR REPLACE INTO prices
                    (instrument_id, as_of, source, price, prev_close, currency)
                VALUES (?, ?, 'manual', ?, NULL, 'INR')
                """,
                (int(row[0]), (today - timedelta(days=days_ago)).isoformat(), price),
            )
    conn.commit()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--seed-demo", action="store_true")
    parser.add_argument("--csv", type=Path, default=None)
    parser.add_argument("--price", action="append", default=[])
    args = parser.parse_args()

    cfg = Config.load()
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    try:
        if args.seed_demo:
            seed_demo_data(conn)
        if args.csv is not None:
            _import_csv(conn, cfg, args.csv)
        if args.price:
            _seed_prices(conn, args.price)
        set_app_settings(conn, {scheduler_setting_keys(spec)[0]: "false" for spec in SCHEDULED_JOBS})
        session = create_session(conn, scope="full")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        print(session.session_id)
    finally:
        conn.close()


if __name__ == "__main__":
    main()
