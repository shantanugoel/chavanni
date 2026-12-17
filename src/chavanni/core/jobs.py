"""Background job registry, flock locking, job_runs tracking, and SQLite backups."""

from __future__ import annotations

import fcntl
import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from chavanni.core.clock import to_ist_date, today_ist
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.feeds.amfi import sync_amfi_nav
from chavanni.core.feeds.benchmark import sync_nifty_benchmark
from chavanni.core.feeds.equity_metadata import sync_equity_metadata
from chavanni.core.feeds.historical_equity import sync_historical_equity_prices
from chavanni.core.feeds.historical_mf import sync_historical_mf_navs
from chavanni.core.feeds.mf_portfolios import sync_mf_portfolios
from chavanni.core.feeds.nse_bhavcopy import sync_nse_bhavcopy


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
    daily_dir.mkdir(parents=True, exist_ok=True)
    monthly_dir.mkdir(parents=True, exist_ok=True)

    dest = daily_dir / f"chavanni-{today.isoformat()}.db"
    tmp_dest = daily_dir / f".chavanni-{today.isoformat()}.db.tmp"
    if tmp_dest.exists():
        tmp_dest.unlink()

    dst_conn = sqlite3.connect(str(tmp_dest))
    try:
        conn.backup(dst_conn)
        check = dst_conn.execute("PRAGMA integrity_check").fetchone()
        if check is None or check[0] != "ok":
            raise RuntimeError(f"Backup integrity_check failed: {check}")
    finally:
        dst_conn.close()

    tmp_dest.replace(dest)

    # Monthly snapshot copy on 1st of month or if current month snapshot missing
    month_dest = monthly_dir / f"chavanni-{today.strftime('%Y-%m')}.db"
    if not month_dest.exists():
        month_tmp = monthly_dir / f".chavanni-{today.strftime('%Y-%m')}.db.tmp"
        if month_tmp.exists():
            month_tmp.unlink()
        month_conn = sqlite3.connect(str(month_tmp))
        try:
            conn.backup(month_conn)
            check = month_conn.execute("PRAGMA integrity_check").fetchone()
            if check is None or check[0] != "ok":
                raise RuntimeError(f"Monthly backup integrity_check failed: {check}")
        except Exception:
            month_conn.close()
            month_tmp.unlink(missing_ok=True)
            raise
        month_conn.close()
        month_tmp.replace(month_dest)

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


def run_job(config: Config, job_name: str) -> JobResult:
    """Execute a registered job under non-blocking flock and record job_runs row."""
    if job_name not in JOBS:
        raise KeyError(f"Unknown job '{job_name}'. Available: {', '.join(sorted(JOBS))}")

    config.ensure_dirs()
    lock_path: Path = config.locks_dir / f"{job_name}.lock"
    lock_fh = lock_path.open("w")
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
