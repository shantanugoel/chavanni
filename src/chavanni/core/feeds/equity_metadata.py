"""NSE index constituent sector & market-cap metadata sync and ETF classification."""

from __future__ import annotations

import csv
import io
import json
import re
import sqlite3

import httpx

from chavanni.core.clock import today_ist
from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.models import effective_instrument_kind
from chavanni.core.tax.fund_class import (
    EQUITY_ORIENTED,
    LISTING_STATUS_INDIAN,
    automatic_class,
    listing_status,
)

BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/csv,text/plain,*/*;q=0.8",
    "Referer": "https://www.nseindia.com/",
}

NSE_INDICES_BASE = "https://nsearchives.nseindia.com/content/indices"
NIFTY_INDICES_FALLBACK_BASE = "https://www.niftyindices.com/IndexConstituent"

INDEX_CAP_SOURCES: tuple[tuple[str, str | None], ...] = (
    ("ind_nifty100list.csv", "Large Cap"),
    ("ind_niftymidcap150list.csv", "Mid Cap"),
    ("ind_niftysmallcap250list.csv", "Small Cap"),
    ("ind_niftymicrocap250_list.csv", "Small Cap"),
    ("ind_nifty500list.csv", None),  # Sector fallback only
)

def parse_nse_index_csv(text: str) -> list[dict[str, str]]:
    """Parse NSE / NiftyIndices constituent CSV into normalized rows."""
    cleaned = text.lstrip("\ufeff").strip()
    if not cleaned:
        return []
    reader = csv.DictReader(io.StringIO(cleaned))
    if not reader.fieldnames:
        return []
    norm_fields = {re.sub(r"[^a-z0-9]+", "_", f.strip().lower()).strip("_"): f for f in reader.fieldnames if f}

    def _get(raw: dict[str, str | None], *keys: str) -> str:
        for k in keys:
            orig = norm_fields.get(k)
            if orig is not None and raw.get(orig):
                return str(raw[orig]).strip()
        return ""

    out: list[dict[str, str]] = []
    for raw in reader:
        isin = _get(raw, "isin_code", "isin").upper()
        symbol = _get(raw, "symbol", "ticker", "tckrsymb").upper()
        industry = _get(raw, "industry", "sector")
        company = _get(raw, "company_name", "name")
        series = _get(raw, "series").upper()
        if not isin and not symbol:
            continue
        out.append(
            {
                "company_name": company,
                "industry": industry,
                "symbol": symbol,
                "series": series,
                "isin": isin,
            }
        )
    return out


def classify_etf_metadata(
    name: str,
    ticker: str | None = None,
    category: str | None = None,
) -> tuple[str, str]:
    """Return deterministic (sector, market_cap) for an equity-oriented ETF."""
    txt = f"{ticker or ''} {name} {category or ''}".upper()

    if any(k in txt for k in ("BANK", "PVTBAN", "PSUBNK", "BFSI", "FINANC")):
        sector = "Financial Services"
    elif any(k in txt for k in (" IT ", "ITBEES", "TECH", "NIFTYIT", "DIGITAL")):
        sector = "Information Technology"
    elif any(k in txt for k in ("PHARMA", "HEALTH")):
        sector = "Healthcare"
    elif "AUTO" in txt:
        sector = "Automobile and Auto Components"
    elif any(k in txt for k in ("FMCG", "CONSUM")):
        sector = "Fast Moving Consumer Goods"
    elif "INFRA" in txt:
        sector = "Construction"
    elif "METAL" in txt:
        sector = "Metals & Mining"
    elif any(k in txt for k in ("ENERGY", "OIL")):
        sector = "Oil, Gas & Consumable Fuels"
    elif "REALTY" in txt:
        sector = "Realty"
    elif any(k in txt for k in ("CPSE", "PSU")):
        sector = "Diversified (PSU ETF)"
    elif any(k in txt for k in ("NASDAQ", "MON100", "MAFANG", "S&P", "HNGSNG", "HANGSENG", "GLOBAL", "WORLD")):
        sector = "Global / International Equity"
    else:
        sector = "Broad Market Index (ETF)"

    if any(k in txt for k in ("MID", "MIDCAP", "MID150", "MOM100")):
        market_cap = "Mid Cap"
    elif any(k in txt for k in ("SMALL", "SML")):
        market_cap = "Small Cap"
    elif any(k in txt for k in ("FLEXI", "MULTI", "500")):
        market_cap = "Multi Cap"
    else:
        market_cap = "Large Cap"

    return sector, market_cap


def _is_equity_oriented_etf(
    name: str,
    ticker: str | None,
    category: str | None,
    sub_category: str | None,
    *,
    isin: str | None = None,
    metadata: dict[str, object] | None = None,
    amfi_code: str | None = None,
) -> bool:
    # Sector and market-cap enrichment is for ETFs that hold Indian shares; the one classifier decides.
    found = automatic_class(
        kind="etf",
        name=name,
        category=category,
        sub_category=sub_category,
        ticker=ticker,
        isin=isin,
        metadata=metadata,
        amfi_code=amfi_code,
    )
    return found.basis_on(today_ist()) == EQUITY_ORIENTED


def sync_equity_metadata(
    conn: sqlite3.Connection,
    http: httpx.Client | None = None,
    *,
    csv_overrides: dict[str, str] | None = None,
) -> dict[str, int]:
    """Fetch NSE index constituent CSVs to enrich equity/MF sectors & market caps, plus ETF classification."""
    meta_by_isin: dict[str, tuple[str | None, str | None]] = {}
    meta_by_symbol: dict[str, tuple[str | None, str | None]] = {}
    indices_fetched = 0
    last_failure = "no usable rows"

    own_client = http is None and csv_overrides is None
    client = http or (httpx.Client(timeout=20.0, follow_redirects=True, headers=BROWSER_HEADERS) if csv_overrides is None else None)
    try:
        for fname, cap_label in INDEX_CAP_SOURCES:
            csv_text: str | None = None
            if csv_overrides is not None:
                csv_text = csv_overrides.get(fname)
            elif client is not None:
                for base in (NSE_INDICES_BASE, NIFTY_INDICES_FALLBACK_BASE):
                    try:
                        resp = client.get(f"{base}/{fname}")
                        if resp.status_code == 200 and "ISIN" in resp.text[:300].upper():
                            csv_text = resp.text
                            break
                        last_failure = f"HTTP {resp.status_code}"
                    except Exception as exc:
                        last_failure = type(exc).__name__
            if not csv_text:
                continue

            rows = parse_nse_index_csv(csv_text)
            if not rows:
                continue
            indices_fetched += 1
            for r in rows:
                ind = r["industry"] or None
                isin = r["isin"]
                sym = r["symbol"]
                if isin:
                    prev_sec, prev_cap = meta_by_isin.get(isin, (None, None))
                    meta_by_isin[isin] = (prev_sec or ind, prev_cap or cap_label)
                if sym:
                    prev_sec, prev_cap = meta_by_symbol.get(sym, (None, None))
                    meta_by_symbol[sym] = (prev_sec or ind, prev_cap or cap_label)
    finally:
        if own_client and client is not None:
            client.close()

    instruments_updated = 0
    mf_holdings_updated = 0
    etfs_classified = 0

    with write_tx(conn):
        eq_rows = conn.execute(
            """
            SELECT id, kind, isin, amfi_code, ticker, name, category, sub_category,
                   sector, market_cap, currency, metadata
            FROM instruments
            WHERE kind = 'equity'
            """
        ).fetchall()
        for r in eq_rows:
            try:
                meta = json.loads(r["metadata"] or "{}")
            except (TypeError, ValueError):
                meta = {}
            meta_dict = meta if isinstance(meta, dict) else {}
            eff_kind = effective_instrument_kind(
                kind=str(r["kind"]),
                isin=r["isin"],
                ticker=r["ticker"],
                name=str(r["name"] or ""),
                category=r["category"],
                sub_category=r["sub_category"],
                metadata=meta_dict,
            )
            if (
                listing_status(
                    r["kind"],
                    r["isin"],
                    metadata=meta_dict,
                    effective_kind=eff_kind,
                    amfi_code=r["amfi_code"],
                    currency=r["currency"],
                )
                != LISTING_STATUS_INDIAN
            ):
                continue
            isin = str(r["isin"] or "").strip().upper()
            sym = str(r["ticker"] or "").strip().upper()
            sec, cap = meta_by_isin.get(isin) or meta_by_symbol.get(sym) or (None, None)
            if not sec and not cap:
                continue
            cur_sec = r["sector"] if r["sector"] and str(r["sector"]).strip() else None
            cur_cap = r["market_cap"] if r["market_cap"] and str(r["market_cap"]).strip() else None
            # NSE's current index lists are the source of these labels. A stored
            # value is only kept when this sync has no newer classification.
            new_sec = sec or cur_sec
            new_cap = cap or cur_cap
            if new_sec != r["sector"] or new_cap != r["market_cap"]:
                conn.execute(
                    "UPDATE instruments SET sector = ?, market_cap = ? WHERE id = ?",
                    (new_sec, new_cap, int(r["id"])),
                )
                instruments_updated += 1

        # Backfill market_cap (and empty sector) on mf_portfolio_holdings
        mf_isins = [
            str(r["holding_isin"]).upper()
            for r in conn.execute(
                "SELECT DISTINCT holding_isin FROM mf_portfolio_holdings WHERE market_cap IS NULL OR sector IS NULL"
            ).fetchall()
        ]
        for h_isin in mf_isins:
            sec, cap = meta_by_isin.get(h_isin, (None, None))
            if not sec and not cap:
                continue
            cur = conn.execute(
                """
                UPDATE mf_portfolio_holdings
                SET market_cap = COALESCE(NULLIF(trim(market_cap), ''), ?),
                    sector = COALESCE(NULLIF(trim(sector), ''), ?)
                WHERE UPPER(holding_isin) = ?
                  AND (market_cap IS NULL OR trim(market_cap) = '' OR sector IS NULL OR trim(sector) = '')
                """,
                (cap, sec, h_isin),
            )
            mf_holdings_updated += max(0, cur.rowcount)

        # Classify held equity-oriented ETFs missing sector/market_cap
        etf_rows = conn.execute(
            """
            SELECT DISTINCT i.id, i.isin, i.amfi_code, i.name, i.ticker,
                            i.category, i.sub_category, i.sector, i.market_cap, i.metadata
            FROM instruments i
            JOIN ledger_events le ON le.instrument_id = i.id
            WHERE i.kind = 'etf'
              AND (i.sector IS NULL OR trim(i.sector) = '' OR i.market_cap IS NULL OR trim(i.market_cap) = '')
            """
        ).fetchall()
        for r in etf_rows:
            try:
                meta = json.loads(r["metadata"] or "{}")
            except (TypeError, ValueError):
                meta = {}
            meta_dict = meta if isinstance(meta, dict) else {}
            if not _is_equity_oriented_etf(
                r["name"],
                r["ticker"],
                r["category"],
                r["sub_category"],
                isin=r["isin"],
                metadata=meta_dict,
                amfi_code=r["amfi_code"],
            ):
                continue
            sec, cap = classify_etf_metadata(r["name"], r["ticker"], r["category"])
            cur_sec = r["sector"] if r["sector"] and str(r["sector"]).strip() else None
            cur_cap = r["market_cap"] if r["market_cap"] and str(r["market_cap"]).strip() else None
            conn.execute(
                "UPDATE instruments SET sector = ?, market_cap = ? WHERE id = ?",
                (cur_sec or sec, cur_cap or cap, int(r["id"])),
            )
            etfs_classified += 1

    # Raised after the ETF classification above is saved: that needs no download.
    if csv_overrides is None and indices_fetched == 0:
        raise RuntimeError(
            f"None of NSE's index lists could be read ({last_failure}), so sectors and market caps "
            "were not updated."
        )

    return {
        "indices_fetched": indices_fetched,
        "instruments_updated": instruments_updated,
        "mf_holdings_updated": mf_holdings_updated,
        "etfs_classified": etfs_classified,
    }
