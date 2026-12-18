"""Offline monthly MF portfolio disclosure bulk sync (captn3m0/india-mutual-funds-info)."""

from __future__ import annotations

import re
import sqlite3
import tempfile
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import BinaryIO

import httpx
import zstandard as zstd

from chavanni.core.clock import today_ist
from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.disclosure_rows import classify_listed_row
from chavanni.core.ledger.models import is_etf_instrument

PORTFOLIO_DB_RELEASE_API = (
    "https://api.github.com/repos/captn3m0/india-mutual-funds-info/releases/latest"
)
MAX_DECOMPRESSED_BYTES = 4 * 1024 * 1024 * 1024  # 4 GiB cap

_STOP_WORDS = frozenset(
    {
        "direct",
        "regular",
        "plan",
        "growth",
        "option",
        "idcw",
        "dividend",
        "payout",
        "reinvestment",
        "reinvest",
        "bonus",
        "normal",
        "retail",
        "institutional",
        "monthly",
        "quarterly",
        "annual",
        "weekly",
        "daily",
        "default",
        "fund",
        "scheme",
        "mutual",
        "erstwhile",
        "formerly",
    }
)

_COMPOUND_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("fund of funds", "fof"),
    ("fund of fund", "fof"),
    ("flexi cap", "flexicap"),
    ("large cap", "largecap"),
    ("mid cap", "midcap"),
    ("small cap", "smallcap"),
    ("multi cap", "multicap"),
    ("blue chip", "bluechip"),
    ("tax saver", "taxsaver"),
    ("nifty 50", "nifty50"),
    ("nifty next 50", "niftynext50"),
    ("midcap 150", "midcap150"),
    ("smallcap 250", "smallcap250"),
    ("icici pru", "icici prudential"),
    ("absl", "aditya birla sun life"),
    ("ppfas", "parag parikh"),
    ("kotak mahindra", "kotak"),
    ("nippon india", "nippon"),
    ("mirae asset", "mirae"),
    ("franklin templeton", "franklin"),
)

_NON_EQUITY_HINTS = (
    "debt",
    "bond",
    "ncd",
    "debenture",
    "money market",
    "cash",
    "treps",
    "repo",
    "gilt",
    "g-sec",
    "gsec",
    "sdl",
    "commercial paper",
    "certificate of deposit",
    "treasury bill",
    "t-bill",
    "mutual fund",
    "reit",
    "invit",
    "net current",
    "reverse repo",
    "fixed deposit",
)


def _normalize_month(raw_val: object) -> str | None:
    s = str(raw_val or "").strip()
    if not s:
        return None
    m_dash = re.match(r"^(\d{4})-(\d{2})(?:-\d{2})?$", s)
    if m_dash:
        yr, mo = int(m_dash.group(1)), int(m_dash.group(2))
        if 1990 <= yr <= 2100 and 1 <= mo <= 12:
            return f"{yr:04d}-{mo:02d}"
        return None
    m6 = re.match(r"^(\d{4})(\d{2})(?:\d{2})?$", s)
    if m6:
        yr, mo = int(m6.group(1)), int(m6.group(2))
        if 1990 <= yr <= 2100 and 1 <= mo <= 12:
            return f"{yr:04d}-{mo:02d}"
    return None


def _normalize_scheme_name(name: str, amc: str | None = None) -> tuple[str, list[str]]:
    """Return (canonical_joined_name, significant_tokens) for deterministic MF name matching."""
    txt = f"{amc or ''} {name}".lower()
    txt = re.sub(r"\([^)]*\)", " ", txt)
    txt = txt.replace("&", " and ")
    txt = re.sub(r"[^a-z0-9]+", " ", txt)
    txt = " ".join(txt.split())
    for src, dst in _COMPOUND_REPLACEMENTS:
        txt = re.sub(rf"\b{re.escape(src)}\b", dst, txt)
    tokens: list[str] = []
    seen: set[str] = set()
    for tok in txt.split():
        if tok in _STOP_WORDS:
            continue
        if tok not in seen:
            seen.add(tok)
            tokens.append(tok)
    return " ".join(tokens), tokens


def _match_held_to_scheme_id(
    held_rows: list[sqlite3.Row],
    ext_schemes: list[sqlite3.Row],
    *,
    isin_map: dict[str, str],
    amfi_map: dict[str, str],
) -> dict[int, str]:
    """Match held DB MF instruments to external `portfolio.db` scheme_id values."""
    ext_index: list[tuple[str, str, set[str], set[str], bool, bool]] = []
    exact_norm_lookup: dict[str, list[str]] = defaultdict(list)

    for sr in ext_schemes:
        sid = str(sr["scheme_id"] or "").strip()
        sname = str(sr["name"] or "").strip()
        samc = str(sr["amc"] or "").strip()
        if not sid or not sname:
            continue
        norm_str, toks = _normalize_scheme_name(sname)
        _, amc_toks = _normalize_scheme_name(samc)
        tok_set = set(toks)
        amc_set = set(amc_toks)
        is_fof = "fof" in tok_set
        is_idx = "index" in tok_set or "nifty" in norm_str or "sensex" in norm_str
        ext_index.append((sid, norm_str, tok_set, amc_set, is_fof, is_idx))
        if norm_str:
            exact_norm_lookup[norm_str].append(sid)

    matched: dict[int, str] = {}
    for hr in held_rows:
        inst_id = int(hr["id"])
        isin = str(hr["isin"] or "").strip().upper()
        amfi = str(hr["amfi_code"] or "").strip()
        name = str(hr["name"] or "").strip()
        amc = str(hr["amc"] or "").strip()

        if isin and isin in isin_map:
            matched[inst_id] = isin_map[isin]
            continue
        if amfi and amfi in amfi_map:
            matched[inst_id] = amfi_map[amfi]
            continue

        norm_held, held_toks = _normalize_scheme_name(name)
        if not norm_held:
            continue
        exact = exact_norm_lookup.get(norm_held)
        if exact:
            matched[inst_id] = exact[0]
            continue

        held_set = set(held_toks)
        _, held_amc_toks = _normalize_scheme_name(amc)
        held_amc_set = set(held_amc_toks)
        held_is_fof = "fof" in held_set
        held_is_idx = "index" in held_set or "nifty" in norm_held or "sensex" in norm_held

        best_sid: str | None = None
        best_score = 0.0
        for sid, _ext_norm, ext_set, ext_amc_set, ext_fof, ext_idx in ext_index:
            if not ext_set:
                continue
            if held_is_fof != ext_fof or held_is_idx != ext_idx:
                continue
            inter = len(held_set & ext_set)
            if inter == 0:
                continue
            union = len(held_set | ext_set)
            jaccard = inter / union
            contain = inter / min(len(held_set), len(ext_set))
            score = 0.65 * jaccard + 0.35 * contain
            if held_amc_set and ext_amc_set and (held_amc_set & ext_amc_set):
                score += 0.05
            elif ext_amc_set and (held_set & ext_amc_set):
                score += 0.03
            if score > best_score:
                best_score = score
                best_sid = sid

        if best_sid is not None and best_score >= 0.72:
            matched[inst_id] = best_sid

    return matched


def _row_section(section: str | None, subsection: str | None) -> str:
    return " ".join(part.strip() for part in (section, subsection) if part and part.strip())


def _is_hedged_row(section: str | None, subsection: str | None, name: str) -> int:
    sec_txt = f"{section or ''} {subsection or ''}".lower()
    full_txt = f"{sec_txt} {name.lower()}"
    return 1 if any(k in full_txt for k in ("deriv", "hedg", "future", "option")) else 0


def _clean_industry(val: object) -> str | None:
    s = str(val or "").strip()
    if not s or s.lower() in ("none", "null", "na", "n/a", "-", "others", "other"):
        return None
    return s


def _backfill_direct_equity_sectors(
    conn: sqlite3.Connection,
    ext: sqlite3.Connection,
    *,
    industry_col: str,
    section_col: str | None,
    subsection_col: str | None,
) -> int:
    missing = conn.execute(
        """
        SELECT id, isin FROM instruments
        WHERE kind = 'equity' AND isin IS NOT NULL AND (sector IS NULL OR trim(sector) = '')
        """
    ).fetchall()
    if not missing:
        return 0
    isin_to_ids: dict[str, list[int]] = defaultdict(list)
    for r in missing:
        isin_to_ids[str(r["isin"]).upper()].append(int(r["id"]))

    isins = list(isin_to_ids.keys())
    ph = ",".join("?" for _ in isins)
    sec_expr = section_col or "''"
    sub_expr = subsection_col or "''"
    rows = ext.execute(
        f"""
        SELECT UPPER(isin) AS isin, {industry_col} AS ind, {sec_expr} AS sec, {sub_expr} AS sub, name
        FROM holdings
        WHERE UPPER(isin) IN ({ph}) AND {industry_col} IS NOT NULL AND trim({industry_col}) != ''
        """,
        isins,
    ).fetchall()

    counts_by_isin: dict[str, Counter[str]] = defaultdict(Counter)
    for r in rows:
        ind = _clean_industry(r["ind"])
        if ind is None:
            continue
        row_name = str(r["name"] or "")
        row_section = _row_section(r["sec"], r["sub"])
        is_hedged = _is_hedged_row(r["sec"], r["sub"], row_name)
        if not is_hedged and classify_listed_row(
            str(r["isin"] or ""), row_name, row_section
        ) == "share":
            counts_by_isin[str(r["isin"])][ind] += 1

    updated = 0
    with write_tx(conn):
        for isin, counter in counts_by_isin.items():
            best_sector = counter.most_common(1)[0][0]
            for iid in isin_to_ids.get(isin, []):
                conn.execute(
                    "UPDATE instruments SET sector = ? WHERE id = ? AND (sector IS NULL OR trim(sector) = '')",
                    (best_sector, iid),
                )
                updated += 1
    return updated


class _CappedWriter:
    """Binary writer wrapper that aborts decompression if output exceeds max_bytes."""

    def __init__(self, out: BinaryIO, max_bytes: int) -> None:
        self._out = out
        self._max_bytes = max_bytes
        self._written = 0

    def write(self, data: bytes | bytearray | memoryview) -> int:
        self._written += len(data)
        if self._written > self._max_bytes:
            cap_mib = self._max_bytes // (1024 * 1024)
            raise ValueError(f"Decompressed portfolio.db exceeds safety cap ({cap_mib} MiB).")
        return self._out.write(data)

    def flush(self) -> None:
        self._out.flush()


def _is_lookthrough_fund(row: sqlite3.Row) -> bool:
    """Held mutual funds and equity ETFs whose monthly portfolio can be opened up."""
    kind = str(row["kind"] or "").strip().lower()
    if kind in ("mutual_fund", "etf"):
        return True
    if kind == "equity":
        return is_etf_instrument(
            kind="equity",
            name=row["name"],
            ticker=row["ticker"],
            category=row["category"],
            sub_category=row["sub_category"],
            isin=row["isin"],
        )
    return False


def sync_mf_portfolios(
    conn: sqlite3.Connection,
    http: httpx.Client | None = None,
    *,
    local_zst_path: Path | None = None,
    max_decompressed_bytes: int = MAX_DECOMPRESSED_BYTES,
) -> dict[str, int]:
    """Import latest-month underlying stock holdings for held MFs from portfolio.db.zst."""
    held_rows = conn.execute(
        """
        SELECT DISTINCT i.id, i.isin, i.amfi_code, i.name, i.amc, i.kind,
               i.ticker, i.category, i.sub_category
        FROM instruments i
        JOIN ledger_events le ON le.instrument_id = i.id
        WHERE i.kind IN ('mutual_fund', 'etf', 'equity')
        """
    ).fetchall()
    held = [r for r in held_rows if _is_lookthrough_fund(r)]
    if not held:
        return {"held_schemes": 0, "matched_schemes": 0, "holdings_upserted": 0, "equity_sectors_backfilled": 0}

    dctx = zstd.ZstdDecompressor()
    upserted = 0
    matched_count = 0
    backfilled = 0

    with tempfile.NamedTemporaryFile(suffix=".db") as tmp_db:
        capped_out = _CappedWriter(tmp_db, max_decompressed_bytes)
        if local_zst_path is not None:
            with (
                local_zst_path.open("rb") as src,
                dctx.stream_writer(capped_out, closefd=False) as writer,
            ):
                while True:
                    chunk = src.read(1024 * 1024)
                    if not chunk:
                        break
                    writer.write(chunk)
        else:
            own_client = http is None
            client = http or httpx.Client(timeout=120.0, follow_redirects=True)
            try:
                rel = client.get(PORTFOLIO_DB_RELEASE_API)
                rel.raise_for_status()
                assets = rel.json().get("assets", [])
                dl_url = next(
                    (a["browser_download_url"] for a in assets if a["name"].endswith(".db.zst")),
                    None,
                )
                if not dl_url:
                    raise RuntimeError("No .db.zst asset in captn3m0/india-mutual-funds-info release.")
                with (
                    client.stream("GET", dl_url) as resp,
                    dctx.stream_writer(capped_out, closefd=False) as writer,
                ):
                    resp.raise_for_status()
                    for chunk in resp.iter_bytes(chunk_size=1024 * 1024):
                        if chunk:
                            writer.write(chunk)
            finally:
                if own_client:
                    client.close()
        tmp_db.flush()

        ext = sqlite3.connect(f"file:{tmp_db.name}?mode=ro", uri=True)
        ext.row_factory = sqlite3.Row
        try:
            tables = {
                r[0]
                for r in ext.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            cols = (
                {r["name"] for r in ext.execute("PRAGMA table_info(holdings)").fetchall()}
                if "holdings" in tables
                else set()
            )
            captn_cols = {"scheme_id", "isin", "name", "pct_nav"}

            if "schemes" in tables and captn_cols <= cols and ("period" in cols or "as_on" in cols):
                scheme_cols = {r["name"] for r in ext.execute("PRAGMA table_info(schemes)").fetchall()}
                isin_map: dict[str, str] = {}
                amfi_map: dict[str, str] = {}

                if "scheme_isins" in tables:
                    si_cols = {r["name"] for r in ext.execute("PRAGMA table_info(scheme_isins)").fetchall()}
                    sid_col = "scheme_id" if "scheme_id" in si_cols else ("mf_id" if "mf_id" in si_cols else None)
                    if sid_col and "isin" in si_cols:
                        for sr in ext.execute(f"SELECT {sid_col} AS sid, isin FROM scheme_isins"):
                            if sr["isin"] and sr["sid"]:
                                isin_map[str(sr["isin"]).strip().upper()] = str(sr["sid"]).strip()
                if "scheme_amfi_codes" in tables:
                    sa_cols = {r["name"] for r in ext.execute("PRAGMA table_info(scheme_amfi_codes)").fetchall()}
                    sid_col = "scheme_id" if "scheme_id" in sa_cols else ("mf_id" if "mf_id" in sa_cols else None)
                    code_col = "amfi_code" if "amfi_code" in sa_cols else ("scheme_code" if "scheme_code" in sa_cols else None)
                    if sid_col and code_col:
                        for sr in ext.execute(f"SELECT {sid_col} AS sid, {code_col} AS code FROM scheme_amfi_codes"):
                            if sr["code"] and sr["sid"]:
                                amfi_map[str(sr["code"]).strip()] = str(sr["sid"]).strip()

                sel_cols = ["scheme_id", "name", "amc" if "amc" in scheme_cols else "'' AS amc"]
                if "isin" in scheme_cols:
                    sel_cols.append("isin")
                if "amfi_code" in scheme_cols:
                    sel_cols.append("amfi_code")
                ext_schemes = ext.execute(f"SELECT {', '.join(sel_cols)} FROM schemes").fetchall()
                for sr in ext_schemes:
                    sid = str(sr["scheme_id"] or "").strip()
                    if not sid:
                        continue
                    if "isin" in scheme_cols and sr["isin"]:
                        isin_map.setdefault(str(sr["isin"]).strip().upper(), sid)
                    if "amfi_code" in scheme_cols and sr["amfi_code"]:
                        amfi_map.setdefault(str(sr["amfi_code"]).strip(), sid)

                inst_to_ext = _match_held_to_scheme_id(
                    held,
                    ext_schemes,
                    isin_map=isin_map,
                    amfi_map=amfi_map,
                )
                matched_count = len(inst_to_ext)

                period_col = "period" if "period" in cols else "as_on"
                as_on_expr = "as_on" if "as_on" in cols else "NULL AS as_on"
                sec_expr = "section" if "section" in cols else "'' AS section"
                sub_expr = "subsection" if "subsection" in cols else "'' AS subsection"
                ind_col = "industry_rating" if "industry_rating" in cols else ("industry" if "industry" in cols else None)
                ind_expr = ind_col if ind_col else "NULL AS industry_rating"

                if inst_to_ext:
                    ext_sids = sorted(set(inst_to_ext.values()))
                    ph = ",".join("?" for _ in ext_sids)
                    # Pick the newest valid month that is not after today (a damaged 2099-12 row
                    # never wins over a real month, and an unreadable month is ignored).
                    period_pairs = ext.execute(
                        f"SELECT scheme_id, {period_col} AS p_val, {as_on_expr} FROM holdings "
                        f"WHERE scheme_id IN ({ph}) GROUP BY scheme_id, {period_col}, "
                        f"{'as_on' if 'as_on' in cols else period_col}",
                        ext_sids,
                    ).fetchall()
                    current_month = today_ist().strftime("%Y-%m")
                    best_by_ext: dict[str, tuple[str, object]] = {}
                    for pr in period_pairs:
                        month_candidate = _normalize_month(pr["p_val"]) or _normalize_month(pr["as_on"])
                        if not month_candidate or month_candidate > current_month:
                            continue
                        sid = str(pr["scheme_id"])
                        prev = best_by_ext.get(sid)
                        if prev is None or month_candidate > prev[0]:
                            best_by_ext[sid] = (month_candidate, pr["p_val"])

                    ext_to_insts: dict[str, list[int]] = defaultdict(list)
                    for inst_id, ext_sid in inst_to_ext.items():
                        ext_to_insts[ext_sid].append(inst_id)

                    with write_tx(conn):
                        for ext_sid, (_best_month, latest_p) in best_by_ext.items():
                            hrows = ext.execute(
                                f"""
                                SELECT isin, name, pct_nav, {period_col} AS p_val, {as_on_expr},
                                       {sec_expr}, {sub_expr}, {ind_expr} AS ind
                                FROM holdings
                                WHERE scheme_id = ? AND {period_col} = ?
                                """,
                                (ext_sid, latest_p),
                            ).fetchall()
                            parsed_batch: list[tuple[str, str, str, Decimal, str, str | None, int]] = []
                            weight_sum = Decimal("0")
                            for r in hrows:
                                h_isin = str(r["isin"] or "").strip().upper()
                                month_str = _normalize_month(r["p_val"]) or _normalize_month(r["as_on"])
                                if not month_str or month_str > current_month:
                                    continue
                                raw_weight = r["pct_nav"]
                                if raw_weight is None or str(raw_weight).strip() == "":
                                    continue
                                try:
                                    w = Decimal(str(raw_weight))
                                except InvalidOperation:
                                    continue
                                if not w.is_finite() or w == Decimal("0"):
                                    continue
                                h_name = str(r["name"] or "").strip() or (h_isin or "Unnamed holding")
                                section_text = _row_section(r["section"], r["subsection"])
                                is_hedged = _is_hedged_row(r["section"], r["subsection"], h_name)
                                sector_val = _clean_industry(r["ind"])
                                weight_sum += w
                                parsed_batch.append(
                                    (month_str, h_isin, h_name, w, section_text, sector_val, is_hedged)
                                )

                            scale = Decimal("100") if (Decimal("0") < weight_sum <= Decimal("1.5")) else Decimal("1")
                            for inst_id in ext_to_insts[ext_sid]:
                                # Group by month, adding duplicate ISIN weights together. The table
                                # allows one blank-ISIN row per scheme/month/source; further no-ISIN
                                # rows fall into the uncovered part instead of overwriting it.
                                by_month: dict[str, dict[str, dict[str, object]]] = {}
                                for month_str, h_isin, h_name, w, section_text, sector_val, is_hedged in parsed_batch:
                                    group = by_month.setdefault(month_str, {})
                                    key = h_isin  # "" is the one blank-ISIN slot
                                    existing = group.get(key)
                                    if existing is None:
                                        group[key] = {
                                            "isin": h_isin,
                                            "name": h_name,
                                            "weight": w,
                                            "asset_type": section_text,
                                            "sector": sector_val,
                                            "hedged": is_hedged,
                                        }
                                    elif h_isin:
                                        existing["weight"] = Decimal(existing["weight"]) + w  # type: ignore[arg-type]
                                    # a second no-ISIN row of the same month is not stored
                                for month_str, group in by_month.items():
                                    if not group:
                                        continue
                                    # Replace this fund/month/source as one delete+insert in the
                                    # surrounding transaction, only when the new file gave at least
                                    # one usable row. A dropped company disappears.
                                    conn.execute(
                                        "DELETE FROM mf_portfolio_holdings "
                                        "WHERE scheme_id = ? AND month = ? AND source = 'india_mf_info'",
                                        (inst_id, month_str),
                                    )
                                    for slot in group.values():
                                        scaled_w = (
                                            Decimal(slot["weight"]) * scale  # type: ignore[arg-type]
                                        ).quantize(Decimal("0.0001"))
                                        conn.execute(
                                            """
                                            INSERT INTO mf_portfolio_holdings (
                                                scheme_id, month, holding_isin, holding_name, weight,
                                                asset_type, sector, is_hedged, source
                                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'india_mf_info')
                                            """,
                                            (
                                                inst_id,
                                                month_str,
                                                slot["isin"],
                                                slot["name"],
                                                str(scaled_w),
                                                slot["asset_type"],
                                                slot["sector"],
                                                slot["hedged"],
                                            ),
                                        )
                                        upserted += 1

                if ind_col:
                    backfilled = _backfill_direct_equity_sectors(
                        conn,
                        ext,
                        industry_col=ind_col,
                        section_col="section" if "section" in cols else None,
                        subsection_col="subsection" if "subsection" in cols else None,
                    )
            else:
                raise RuntimeError(
                    f"Unsupported portfolio.db schema: tables={sorted(tables)}, holdings_cols={sorted(cols)}"
                )
        finally:
            ext.close()

    return {
        "held_schemes": len(held),
        "matched_schemes": matched_count,
        "holdings_upserted": upserted,
        "equity_sectors_backfilled": backfilled,
    }
