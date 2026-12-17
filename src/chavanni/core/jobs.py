"""Background job registry, flock locking, job_runs tracking, and SQLite backups."""

from __future__ import annotations

import fcntl
import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from chavanni.core.clock import to_ist_date, today_ist
from chavanni.core.config import Config
from chavanni.core.db.backup import write_checked_backup
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.feeds.amfi import sync_amfi_nav
from chavanni.core.feeds.benchmark import sync_nifty_benchmark
from chavanni.core.feeds.equity_metadata import sync_equity_metadata
from chavanni.core.feeds.historical_equity import sync_historical_equity_prices
from chavanni.core.feeds.historical_mf import sync_historical_mf_navs
from chavanni.core.feeds.mf_portfolios import sync_mf_portfolios
from chavanni.core.feeds.nse_bhavcopy import sync_nse_bhavcopy
from chavanni.core.permissions import ensure_private_dir, open_private_lock_file


@dataclass(frozen=True, slots=True)
class JobResult:
    job_name: str
    status: str
    summary: dict


def backup_database(conn: sqlite3.Connection, config: Config) -> dict[str, object]:
    """Create an online SQLite backup, run PRAGMA integrity_check, and prune 14d/12m retention."""
    config.ensure_dirs()
    today = today_ist()
    daily_dir = config.backups_dir / "daily"
    monthly_dir = config.backups_dir / "monthly"
    ensure_private_dir(daily_dir)
    ensure_private_dir(monthly_dir)

    dest = daily_dir / f"chavanni-{today.isoformat()}.db"
    write_checked_backup(conn, dest)

    # Monthly snapshot copy on 1st of month or if current month snapshot missing
    month_dest = monthly_dir / f"chavanni-{today.strftime('%Y-%m')}.db"
    if not month_dest.exists():
        write_checked_backup(conn, month_dest)

    # Retention: 14 daily, 12 monthly
    daily_files = sorted(daily_dir.glob("chavanni-*.db"), reverse=True)
    for old in daily_files[14:]:
        old.unlink(missing_ok=True)
    monthly_files = sorted(monthly_dir.glob("chavanni-*.db"), reverse=True)
    for old in monthly_files[12:]:
        old.unlink(missing_ok=True)

    return {"backup_path": str(dest), "integrity": "ok", "daily_kept": min(len(daily_files), 14)}


def _sync_all(conn: sqlite3.Connection, config: Config) -> dict[str, object]:
    nav = sync_amfi_nav(conn)
    bhav = sync_nse_bhavcopy(conn)
    try:
        bench: dict[str, object] = sync_nifty_benchmark(conn)
    except Exception as exc:
        bench = {"error": str(exc)}
    out: dict[str, object] = {"sync_nav": nav, "sync_bhavcopy": bhav, "sync_benchmark": bench}

    has_mf = (
        conn.execute(
            """
            SELECT 1 FROM instruments i
            JOIN ledger_events le ON le.instrument_id = i.id
            WHERE i.kind = 'mutual_fund' LIMIT 1
            """
        ).fetchone()
        is not None
    )
    if has_mf:
        has_mf_holdings = conn.execute("SELECT 1 FROM mf_portfolio_holdings LIMIT 1").fetchone() is not None
        last_mf_run = conn.execute(
            "SELECT finished_at AS d FROM job_runs WHERE job_name = 'sync-mf-portfolios' AND status = 'ok' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        need_mf_sync = not has_mf_holdings
        if not need_mf_sync and last_mf_run and last_mf_run["d"]:
            try:
                need_mf_sync = (today_ist() - to_ist_date(last_mf_run["d"])) > timedelta(days=30)
            except ValueError:
                need_mf_sync = True
        if need_mf_sync:
            try:
                out["sync_mf_portfolios"] = sync_mf_portfolios(conn)
            except Exception as exc:
                out["sync_mf_portfolios"] = {"error": str(exc)}

    needs_eq_meta = (
        conn.execute(
            """
            SELECT 1 FROM instruments i
            JOIN ledger_events le ON le.instrument_id = i.id
            WHERE i.kind IN ('equity', 'etf')
              AND (i.sector IS NULL OR trim(i.sector) = '' OR i.market_cap IS NULL OR trim(i.market_cap) = '')
            LIMIT 1
            """
        ).fetchone()
        is not None
    )
    if needs_eq_meta:
        try:
            out["sync_equity_metadata"] = sync_equity_metadata(conn)
        except Exception as exc:
            out["sync_equity_metadata"] = {"error": str(exc)}

    needs_hist_mf = (
        conn.execute(
            """
            SELECT 1 FROM instruments i
            JOIN ledger_events le ON le.instrument_id = i.id
            WHERE i.kind = 'mutual_fund'
              AND (SELECT count(*) FROM prices p WHERE p.instrument_id = i.id) < 5
            LIMIT 1
            """
        ).fetchone()
        is not None
    )
    if needs_hist_mf:
        try:
            out["sync_historical_nav"] = sync_historical_mf_navs(conn)
        except Exception as exc:
            out["sync_historical_nav"] = {"error": str(exc)}

    needs_hist_eq = (
        conn.execute(
            """
            SELECT 1 FROM instruments i
            JOIN ledger_events le ON le.instrument_id = i.id
            WHERE i.kind IN ('equity', 'etf', 'sgb')
              AND i.ticker IS NOT NULL AND trim(i.ticker) != ''
              AND (SELECT count(*) FROM prices p WHERE p.instrument_id = i.id) < 5
            LIMIT 1
            """
        ).fetchone()
        is not None
    )
    if needs_hist_eq:
        try:
            out["sync_historical_equity"] = sync_historical_equity_prices(
                conn, min_existing_points=5
            )
        except Exception as exc:
            out["sync_historical_equity"] = {"error": str(exc)}

    return out


JOBS: dict[str, Callable[[sqlite3.Connection, Config], dict]] = {
    "sync-nav": lambda conn, _cfg: sync_amfi_nav(conn),
    "sync-historical-nav": lambda conn, _cfg: sync_historical_mf_navs(conn),
    "sync-historical-equity": lambda conn, _cfg: sync_historical_equity_prices(conn),
    "sync-bhavcopy": lambda conn, _cfg: sync_nse_bhavcopy(conn),
    "sync-equity-metadata": lambda conn, _cfg: sync_equity_metadata(conn),
    "sync-mf-portfolios": lambda conn, _cfg: sync_mf_portfolios(conn),
    "sync-benchmark": lambda conn, _cfg: sync_nifty_benchmark(conn),
    "sync-all": _sync_all,
    "backup": backup_database,
}


# Feed jobs whose results also come from `sync-all`, with the key of their part of its summary and
# the `prices.source` they write.
FEED_JOBS: dict[str, tuple[str, str]] = {
    "sync-nav": ("sync_nav", "amfi_nav"),
    "sync-bhavcopy": ("sync_bhavcopy", "nse_bhavcopy"),
    "sync-benchmark": ("sync_benchmark", ""),
}


@dataclass(frozen=True, slots=True)
class FeedCheck:
    last_checked_at: str | None  # finished_at (UTC) of the latest successful run
    data_date: date | None  # trading/NAV date of the data that run fetched


def _parse_data_date(raw: object) -> date | None:
    if not isinstance(raw, str):
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def latest_feed_check(conn: sqlite3.Connection, job_name: str) -> FeedCheck:
    """When a feed last succeeded (its own job or `sync-all`) and the date of the data it fetched.

    A run that succeeded but found only old data reports that old date. Runs recorded before data
    dates were stored fall back to the newest price of that source for instruments in the ledger.
    """
    part_key, source = FEED_JOBS[job_name]
    row = conn.execute(
        """
        SELECT job_name, finished_at, summary FROM job_runs
        WHERE job_name IN (?, 'sync-all') AND status = 'ok'
        ORDER BY id DESC LIMIT 1
        """,
        (job_name,),
    ).fetchone()
    if row is None:
        return FeedCheck(last_checked_at=None, data_date=None)
    summary: object = None
    try:
        summary = json.loads(row["summary"]) if row["summary"] else None
    except ValueError:
        summary = None
    if isinstance(summary, dict) and row["job_name"] == "sync-all":
        summary = summary.get(part_key)
    data_d: date | None = None
    if isinstance(summary, dict) and "data_date" in summary:
        data_d = _parse_data_date(summary.get("data_date"))
    elif source:
        prow = conn.execute(
            """
            SELECT MAX(as_of) AS d FROM prices
            WHERE source = ? AND instrument_id IN (SELECT DISTINCT instrument_id FROM ledger_events)
            """,
            (source,),
        ).fetchone()
        data_d = _parse_data_date(prow["d"]) if prow else None
    return FeedCheck(last_checked_at=str(row["finished_at"]) if row["finished_at"] else None, data_date=data_d)


def run_job(config: Config, job_name: str) -> JobResult:
    """Execute a registered job under non-blocking flock and record job_runs row."""
    if job_name not in JOBS:
        raise KeyError(f"Unknown job '{job_name}'. Available: {', '.join(sorted(JOBS))}")

    config.ensure_dirs()
    lock_path: Path = config.locks_dir / f"{job_name}.lock"
    lock_fh = open_private_lock_file(lock_path, "w")
    try:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RuntimeError(f"Job '{job_name}' is already running.") from exc

        conn = connect_rw(config.db_path)
        started_at = datetime.now(UTC).isoformat()
        try:
            with write_tx(conn):
                cur = conn.execute(
                    """
                    INSERT INTO job_runs (job_name, status, started_at)
                    VALUES (?, 'running', ?)
                    """,
                    (job_name, started_at),
                )
                run_id = int(cur.lastrowid)

            try:
                summary = JOBS[job_name](conn, config)
                finished_at = datetime.now(UTC).isoformat()
                with write_tx(conn):
                    conn.execute(
                        """
                        UPDATE job_runs
                        SET status = 'ok', finished_at = ?, summary = ?
                        WHERE id = ?
                        """,
                        (finished_at, json.dumps(summary), run_id),
                    )
                return JobResult(job_name=job_name, status="ok", summary=summary)
            except Exception as exc:
                if conn.in_transaction:
                    conn.rollback()
                finished_at = datetime.now(UTC).isoformat()
                err_msg = f"{type(exc).__name__}: {exc}"
                try:
                    with write_tx(conn):
                        conn.execute(
                            """
                            UPDATE job_runs
                            SET status = 'failed', finished_at = ?, error = ?
                            WHERE id = ?
                            """,
                            (finished_at, err_msg, run_id),
                        )
                except Exception:
                    pass
                raise
        finally:
            conn.close()
    finally:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        lock_fh.close()
