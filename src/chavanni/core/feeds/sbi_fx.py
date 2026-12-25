"""SBI daily TT buying exchange-rate feed (`sahilgupta/sbi-fx-ratekeeper`, #328).

Fetches the full public USD CSV so the request never reveals which foreign shares are held.
Only runs when BOTH:
- the `sched_sync_fx_rates_enabled` switch is on, AND
- the ledger contains at least one non-reversed foreign-currency trade (`has_foreign_trades`).

If the downloaded file is damaged, shorter than the saved/bundled archive, or has a narrower date
range, existing saved rates are left untouched and an error is raised.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from datetime import date
from decimal import Decimal

import httpx

from chavanni.core.clock import today_ist
from chavanni.core.db.connect import write_tx
from chavanni.core.fx import (
    DEFAULT_QUOTE,
    SOURCE_SBI_TT_BUY,
    has_foreign_trades,
    load_bundled_sbi_usd_rates,
    parse_sbi_usd_csv,
)
from chavanni.core.settings import get_app_settings

SBI_USD_CSV_URL = (
    "https://raw.githubusercontent.com/sahilgupta/sbi-fx-ratekeeper/main/"
    "csv_files/SBI_REFERENCE_RATES_USD.csv"
)
FX_FEED_ENABLED_KEY = "sched_sync_fx_rates_enabled"
_MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024  # 10 MiB


def fx_rate_feed_enabled(conn: sqlite3.Connection) -> bool:
    """Whether automatic SBI exchange-rate sync is turned on in Settings."""
    return get_app_settings(conn).get(FX_FEED_ENABLED_KEY, "true") == "true"


def _saved_sbi_dates(conn: sqlite3.Connection) -> set[date]:
    rows = conn.execute(
        """
        SELECT as_of
        FROM fx_rates
        WHERE base = 'USD' AND quote = ? AND source = ?
        """,
        (DEFAULT_QUOTE, SOURCE_SBI_TT_BUY),
    ).fetchall()
    return {date.fromisoformat(str(r["as_of"])) for r in rows}


def _download_text(url: str, *, http: httpx.Client | None = None) -> str:
    owns = http is None
    client = (
        http
        if http is not None
        else httpx.Client(
            timeout=30.0,
            follow_redirects=True,
            # Generic User-Agent so GitHub does not learn this host runs Chavanni.
            headers={"User-Agent": "Mozilla/5.0"},
        )
    )
    try:
        resp = client.get(url)
        resp.raise_for_status()
        raw = resp.content
        if len(raw) > _MAX_DOWNLOAD_BYTES:
            raise RuntimeError(
                f"SBI exchange-rate file exceeds {_MAX_DOWNLOAD_BYTES // (1024 * 1024)} MB limit; "
                "kept saved rates."
            )
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise RuntimeError(
                "SBI exchange-rate file is not valid UTF-8; kept saved rates."
            ) from exc
    finally:
        if owns:
            client.close()


def sync_sbi_fx_rates(
    conn: sqlite3.Connection,
    http: httpx.Client | None = None,
    *,
    url: str = SBI_USD_CSV_URL,
    bundled_rates: Mapping[date, tuple[Decimal, str | None]] | None = None,
) -> dict[str, object]:
    """Download and store SBI USD -> INR TT buying rates when enabled and needed."""
    if not fx_rate_feed_enabled(conn):
        return {
            "skipped": True,
            "reason": "SBI exchange-rate sync is off in Settings -> Sync & Backups.",
            "data_date": None,
        }
    if not has_foreign_trades(conn):
        return {
            "skipped": True,
            "reason": "No foreign-currency trades in the ledger; no request was made.",
            "data_date": None,
        }

    text = _download_text(url, http=http)
    try:
        parsed = parse_sbi_usd_csv(text, max_date=today_ist())
    except ValueError as exc:
        raise RuntimeError(
            f"Downloaded SBI exchange-rate file is damaged ({exc}); kept saved rates."
        ) from exc

    if not parsed:
        raise RuntimeError(
            "Downloaded SBI exchange-rate file contained no valid non-zero USD rates; "
            "kept saved rates."
        )

    new_count = len(parsed)
    new_min = min(parsed)
    new_max = max(parsed)
    parsed_dates = set(parsed.keys())

    db_dates = _saved_sbi_dates(conn)
    bundled = load_bundled_sbi_usd_rates() if bundled_rates is None else bundled_rates
    bundled_dates = set(bundled.keys())

    for label, ref_dates in (
        ("saved database archive", db_dates),
        ("bundled archive", bundled_dates),
    ):
        if not ref_dates:
            continue
        ref_count = len(ref_dates)
        ref_min = min(ref_dates)
        ref_max = max(ref_dates)
        if new_count < ref_count:
            raise RuntimeError(
                f"Downloaded SBI exchange-rate file is shorter than the {label} "
                f"({new_count} days vs {ref_count}); kept saved rates. "
                "If upstream removed older rows, wait for an updated bundled copy or enter rates by hand."
            )
        if new_min > ref_min or new_max < ref_max:
            raise RuntimeError(
                f"Downloaded SBI exchange-rate file covers a narrower date range "
                f"({new_min.isoformat()} to {new_max.isoformat()}) than the {label} "
                f"({ref_min.isoformat()} to {ref_max.isoformat()}); kept saved rates."
            )
        missing_dates = sorted(ref_dates - parsed_dates)
        if missing_dates:
            sample = ", ".join(d.isoformat() for d in missing_dates[:3])
            extra = f" (+{len(missing_dates) - 3} more)" if len(missing_dates) > 3 else ""
            raise RuntimeError(
                f"Downloaded SBI exchange-rate file is missing {len(missing_dates)} date(s) "
                f"present in the {label} ({sample}{extra}); kept saved rates. "
                "If upstream removed older rows, wait for an updated bundled copy or enter rates by hand."
            )

    rows_to_insert = [
        ("USD", DEFAULT_QUOTE, d.isoformat(), SOURCE_SBI_TT_BUY, str(rate), ref)
        for d, (rate, ref) in parsed.items()
    ]
    with write_tx(conn):
        conn.execute(
            "DELETE FROM fx_rates WHERE base = 'USD' AND quote = ? AND source = ?",
            (DEFAULT_QUOTE, SOURCE_SBI_TT_BUY),
        )
        conn.executemany(
            """
            INSERT INTO fx_rates (base, quote, as_of, source, rate, source_ref)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            rows_to_insert,
        )

    return {
        "skipped": False,
        "source": SOURCE_SBI_TT_BUY,
        "base": "USD",
        "quote": DEFAULT_QUOTE,
        "rates_saved": new_count,
        "first_date": new_min.isoformat(),
        "data_date": new_max.isoformat(),
    }
