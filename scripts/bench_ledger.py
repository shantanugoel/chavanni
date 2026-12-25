"""Synthetic large-portfolio benchmark for ledger load, holdings, TWR and /api/overview.

Default scenario (issue #29): 16,000 instruments x 250 days, about 50 held. By default prices
are stored only for the instruments that matter (the held funds and the benchmark), as the feeds
do now; pass --all-prices to also store 250 daily prices for every unheld instrument (the
pre-#29 database shape) and prove load_ledger ignores them. Also prints the database size and the
peak Python memory used by load_ledger.

Usage: uv run python scripts/bench_ledger.py [--instruments 16000] [--days 250] [--held 50] [--all-prices]
Creates an isolated temp database; never touches your real data directory.
"""

from __future__ import annotations

import argparse
import os
import random
import resource
import tempfile
import time
from datetime import UTC, date, datetime, timedelta
from pathlib import Path


def _db_size_mb(db_path: Path) -> float:
    total = 0
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(db_path) + suffix)
        if p.exists():
            total += p.stat().st_size
    return total / (1024 * 1024)


def build_db(
    db_path: Path,
    instruments: int,
    days: int,
    held: int,
    *,
    all_prices: bool,
) -> tuple[int, int]:
    from chavanni.core.clock import today_ist
    from chavanni.core.db.connect import connect_rw, write_tx
    from chavanni.core.db.migrate import migrate

    migrate(db_path)
    conn = connect_rw(db_path)
    rnd = random.Random(42)
    now = datetime.now(UTC).isoformat()
    today = today_ist()
    start = today - timedelta(days=days - 1)
    price_dates = [start + timedelta(days=i) for i in range(days)]
    n_events = 0
    n_prices = 0
    with write_tx(conn):
        conn.execute("INSERT INTO pans (pan, label, is_primary, created_at) VALUES ('ABCDE1234F','Me',1,?)", (now,))
        conn.execute(
            "INSERT INTO import_files (sha256, filename, parser_version, source_kind, imported_at) "
            "VALUES ('x','bench.pdf','v1','cas_cams',?)",
            (now,),
        )
        bench = conn.execute(
            "INSERT INTO instruments (kind, ticker, exchange, name) VALUES ('benchmark','NIFTY50','NSE','Nifty 50')"
        ).lastrowid
        px = 8000.0
        bench_prices: list[tuple[int, str, str, str]] = []
        for d in price_dates:
            px *= 1 + rnd.gauss(0.0004, 0.01)
            bench_prices.append((bench, d.isoformat(), "yahoo_nse", f"{px:.2f}"))
        conn.executemany(
            "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?,?,?,?)",
            bench_prices,
        )
        n_prices += len(bench_prices)

        held_count = max(0, min(held, instruments))
        for s in range(instruments):
            if s < held_count:
                acc = conn.execute(
                    "INSERT INTO accounts (kind, institution, external_id, owner_pan, owner_confirmed_at, created_at) "
                    "VALUES ('mf_folio', ?, ?, 'ABCDE1234F', ?, ?)",
                    (f"AMC {s}", f"F{s}", now, now),
                ).lastrowid
            inst = conn.execute(
                "INSERT INTO instruments (kind, isin, amfi_code, name, category, sub_category, plan_type) "
                "VALUES ('mutual_fund', ?, ?, ?, 'Equity Scheme', 'Flexi Cap Fund', 'direct')",
                (f"INF{s:09d}", str(100000 + s), f"Scheme {s} Direct Growth"),
            ).lastrowid
            nav = 10.0 + s
            navs: list[float] = []
            for _d in price_dates:
                nav *= 1 + rnd.gauss(0.0005, 0.009)
                navs.append(nav)
            if all_prices or s < held_count:
                conn.executemany(
                    "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?,?,?,?)",
                    [
                        (inst, d.isoformat(), "amfi", f"{n:.4f}")
                        for d, n in zip(price_dates, navs, strict=True)
                    ],
                )
                n_prices += len(price_dates)
            if s < held_count:
                # Monthly investments over the last five years, plus a couple of redemptions.
                for m in range(60):
                    d = today - timedelta(days=30 * (59 - m))
                    idx = min(max((d - start).days, 0), days - 1)
                    nav_on = navs[idx]
                    amt = 5000.0
                    qty = amt / nav_on
                    etype = "BUY"
                    if m % 17 == 16:
                        etype, amt, qty = "REDEMPTION", 20000.0, 20000.0 / nav_on
                    conn.execute(
                        "INSERT INTO ledger_events (event_type, account_id, instrument_id, trade_date, quantity, price, "
                        "amount, source_kind, import_file_id, dedup_key, occurrence_index, created_at) "
                        "VALUES (?,?,?,?,?,?,?,'cas_cams',1,?,?,?)",
                        (etype, acc, inst, d.isoformat(), f"{qty:.3f}", f"{nav_on:.4f}", f"{amt:.2f}",
                         f"{s}-{m}", 0, now),
                    )
                    n_events += 1
    # Keep the DB size comparable by moving WAL content into the main file.
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    return n_events, n_prices


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--instruments", type=int, default=16000)
    ap.add_argument("--days", type=int, default=250)
    ap.add_argument("--held", type=int, default=50)
    ap.add_argument(
        "--all-prices",
        action="store_true",
        help="Store prices for every instrument too (the pre-#29 database shape).",
    )
    args = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="chavanni-bench-"))
    os.environ["CHAVANNI_DATA_DIR"] = str(tmp / "data")
    os.environ["CHAVANNI_CONFIG_DIR"] = str(tmp / "config")
    os.environ["CHAVANNI_COOKIE_SECURE"] = "0"
    from chavanni.core.analytics.returns import twr_and_series
    from chavanni.core.clock import today_ist
    from chavanni.core.config import Config
    from chavanni.core.db.connect import connect_rw
    from chavanni.core.ledger.engine import compute_holdings, load_ledger, replay_lots

    cfg = Config.load()
    cfg.ensure_dirs()
    t0 = time.perf_counter()
    n, n_prices = build_db(
        cfg.db_path,
        args.instruments,
        args.days,
        args.held,
        all_prices=args.all_prices,
    )
    print(
        f"built {n} events, {args.instruments} instruments, {n_prices} price rows in "
        f"{time.perf_counter() - t0:.1f}s at {cfg.db_path}"
    )
    db_mb = _db_size_mb(cfg.db_path)
    print(f"db size           {db_mb:7.1f} MB  (mode={'all-prices' if args.all_prices else 'mattered'})")

    conn = connect_rw(cfg.db_path)
    t = time.perf_counter()
    ledger = load_ledger(conn)
    load_s = time.perf_counter() - t
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
    print(
        f"load_ledger       {load_s:7.3f}s  peak={peak / (1024 * 1024):7.1f} MB  "
        f"instruments={len(ledger.instruments)} price_series={len(ledger.prices_by_inst)}"
    )
    # Time one cache check after a write to an unrelated table (job_runs): the cache must notice
    # the commit, hash only what load_ledger reads, keep its entries and return the same Ledger.
    from chavanni.core.db.connect import write_tx
    from chavanni.core.ledger.cache import LedgerCache

    cache = LedgerCache(cfg.db_path)
    try:
        warm = cache.get()
        other = connect_rw(cfg.db_path)
        try:
            with write_tx(other):
                other.execute(
                    "INSERT INTO job_runs (job_name, status, started_at, finished_at, summary) "
                    "VALUES ('bench-unrelated', 'ok', '2026-01-01T00:00:00+00:00', "
                    "'2026-01-01T00:00:00+00:00', '{}')"
                )
        finally:
            other.close()
        t = time.perf_counter()
        checked = cache.get()
        cache_check_ms = (time.perf_counter() - t) * 1000.0
        assert checked is warm
        print(f"cache check       {cache_check_ms:7.1f} ms  (after unrelated job_runs write)")
    finally:
        cache.close()

    t = time.perf_counter()
    rep = replay_lots(ledger)
    print(f"replay_lots       {time.perf_counter() - t:7.3f}s")
    t = time.perf_counter()
    compute_holdings(ledger, rep)
    print(f"compute_holdings  {time.perf_counter() - t:7.3f}s")
    today = today_ist()
    for label, start in (("1Y", today - timedelta(days=365)), ("ALL", date(1990, 1, 1))):
        t = time.perf_counter()
        res = twr_and_series(ledger, start, today)
        print(f"twr {label:<4}          {time.perf_counter() - t:7.3f}s  points={len(res.points)} twr={res.twr_pct} bench={res.benchmark_twr_pct}")

    from fastapi.testclient import TestClient

    from chavanni.web.app import create_app
    from chavanni.web.auth import create_session, session_cookie_name

    sess = create_session(conn, scope="full")
    client = TestClient(create_app(cfg))
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    for path in ("/api/overview?period=1Y", "/api/overview?period=ALL", "/api/holdings", "/api/reconcile",
                 "/api/analytics/look-through", "/api/events"):
        t = time.perf_counter()
        r = client.get(path)
        print(f"GET {path:<32} {r.status_code} {time.perf_counter() - t:7.3f}s")
    conn.close()


if __name__ == "__main__":
    main()
