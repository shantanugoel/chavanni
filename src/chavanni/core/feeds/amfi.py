"""AMFI NAVAll.txt bulk daily feed parser and database sync."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

import httpx

from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.models import is_etf_instrument
from chavanni.core.ledger.scope import instruments_that_matter

AMFI_NAV_URL = "https://portal.amfiindia.com/spages/NAVAll.txt"


@dataclass(frozen=True, slots=True)
class AmfiRow:
    amfi_code: str
    isin_growth: str | None
    isin_reinvest: str | None
    scheme_name: str
    nav: Decimal
    nav_date: date
    amc: str | None
    category: str | None
    sub_category: str | None
    plan_type: str
    option_type: str


def _infer_plan_option(name: str) -> tuple[str, str]:
    low = name.lower()
    plan = "regular" if "regular" in low and "direct" not in low else "direct"
    option = "idcw" if ("idcw" in low or "dividend" in low) else "growth"
    return plan, option


def _classify_basis(category: str | None, sub_category: str | None, scheme_name: str) -> str:
    # Decides a fund's tax class. See docs/tax-rules.md#equity-oriented-fund and
    # docs/tax-rules.md#section-50aa-specified-mutual-fund (known differences: difference 11, #21).
    joined = f"{category or ''} {sub_category or ''} {scheme_name}".lower()
    if any(
        kw in joined
        for kw in (
            "equity",
            "elss",
            "flexi cap",
            "large cap",
            "mid cap",
            "small cap",
            "multi cap",
            "focused",
            "value",
            "contra",
            "sectoral",
            "thematic",
            "nifty",
            "sensex",
            "aggressive hybrid",
            "arbitrage",
        )
    ):
        return "equity_oriented"
    if any(
        kw in joined
        for kw in (
            "debt",
            "liquid",
            "overnight",
            "money market",
            "gilt",
            "corporate bond",
            "banking and psu",
            "short duration",
            "ultra short",
            "low duration",
            "dynamic bond",
        )
    ):
        return "specified_mf"
    return "other"


def parse_nav_all(text: str) -> list[AmfiRow]:
    """Parse AMFI NAVAll.txt text into structured rows."""
    rows: list[AmfiRow] = []
    cur_category: str | None = None
    cur_sub_category: str | None = None
    cur_amc: str | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if ";" not in line:
            if "(" in line and line.endswith(")") and "schemes" in line.lower():
                inner = line[line.find("(") + 1 : -1].strip()
                if " - " in inner:
                    cat, sub = inner.split(" - ", 1)
                    cur_category = cat.strip()
                    cur_sub_category = sub.strip()
                else:
                    cur_category = inner
                    cur_sub_category = None
            elif not line.startswith("Scheme Code"):
                cur_amc = line
            continue

        parts = [p.strip() for p in line.split(";")]
        if len(parts) < 6 or parts[0] == "Scheme Code":
            continue

        amfi_code = parts[0]
        isin_g = parts[1] if parts[1] and parts[1] != "-" else None
        isin_r = parts[2] if parts[2] and parts[2] != "-" else None
        scheme_name = parts[3]

        if len(parts) >= 8:
            # 2026 8-column AMFI format:
            # Scheme Code;ISIN Div Payout/ ISIN Growth;ISIN Div Reinvestment;Scheme Name;Plan;Option;Net Asset Value;Date
            plan_col = parts[4]
            option_col = parts[5]
            nav_str = parts[6]
            date_str = parts[7]
            plan_low = plan_col.lower()
            opt_low = option_col.lower()
            if "regular" in plan_low:
                plan_type = "regular"
            elif "direct" in plan_low:
                plan_type = "direct"
            else:
                plan_type, _ = _infer_plan_option(scheme_name)
            if "idcw" in opt_low or "dividend" in opt_low:
                option_type = "idcw"
            elif "growth" in opt_low:
                option_type = "growth"
            else:
                _, option_type = _infer_plan_option(scheme_name)
            if plan_col and plan_col.lower() not in scheme_name.lower():
                scheme_name = f"{scheme_name} - {plan_col}"
            if option_col and option_col.lower() not in scheme_name.lower():
                scheme_name = f"{scheme_name} - {option_col}"
        else:
            nav_str = parts[4]
            date_str = parts[5]
            plan_type, option_type = _infer_plan_option(scheme_name)

        if not amfi_code.isdigit() or not (isin_g or isin_r):
            continue
        try:
            nav = Decimal(nav_str)
            if not nav.is_finite() or nav <= Decimal("0"):
                continue
        except InvalidOperation:
            continue
        try:
            nav_date = datetime.strptime(date_str, "%d-%b-%Y").date()
        except ValueError:
            continue

        rows.append(
            AmfiRow(
                amfi_code=amfi_code,
                isin_growth=isin_g,
                isin_reinvest=isin_r,
                scheme_name=scheme_name,
                nav=nav,
                nav_date=nav_date,
                amc=cur_amc,
                category=cur_category,
                sub_category=cur_sub_category,
                plan_type=plan_type,
                option_type=option_type,
            )
        )
    return rows


def sync_amfi_nav(
    conn: sqlite3.Connection,
    http: httpx.Client | None = None,
    *,
    raw_text: str | None = None,
) -> dict[str, object]:
    """Download bulk AMFI NAVAll.txt: keep the full catalogue, store prices only for instruments that matter."""
    if raw_text is None:
        if http is None:
            with httpx.Client(timeout=30.0, follow_redirects=True) as client:
                resp = client.get(AMFI_NAV_URL)
                resp.raise_for_status()
                raw_text = resp.text
        else:
            resp = http.get(AMFI_NAV_URL, follow_redirects=True)
            resp.raise_for_status()
            raw_text = resp.text

    parsed = parse_nav_all(raw_text)
    existing_by_isin: dict[str, int] = {
        r["isin"]: int(r["id"])
        for r in conn.execute("SELECT id, isin FROM instruments WHERE isin IS NOT NULL")
        if r["isin"]
    }
    existing_by_amfi: dict[str, int] = {
        r["amfi_code"]: int(r["id"])
        for r in conn.execute("SELECT id, amfi_code FROM instruments WHERE amfi_code IS NOT NULL")
        if r["amfi_code"]
    }

    prices_upserted = 0
    schemes_upserted = 0

    with write_tx(conn):
        matter = instruments_that_matter(conn).priced
        for r in parsed:
            isins = [x for x in (r.isin_growth, r.isin_reinvest) if x]
            matched_id = None
            for code in isins:
                if code in existing_by_isin:
                    matched_id = existing_by_isin[code]
                    break
            if matched_id is None and r.amfi_code in existing_by_amfi:
                matched_id = existing_by_amfi[r.amfi_code]

            primary_isin = r.isin_growth or r.isin_reinvest
            if matched_id is None:
                inst_kind = (
                    "etf"
                    if is_etf_instrument(
                        kind="mutual_fund",
                        name=r.scheme_name,
                        category=r.category,
                        sub_category=r.sub_category,
                    )
                    else "mutual_fund"
                )
                cur = conn.execute(
                    """
                    INSERT INTO instruments (
                        kind, isin, amfi_code, exchange, name, amc,
                        category, sub_category, plan_type, option_type, currency
                    ) VALUES (?, ?, ?, 'AMFI', ?, ?, ?, ?, ?, ?, 'INR')
                    ON CONFLICT(isin) DO UPDATE SET
                        amfi_code = COALESCE(excluded.amfi_code, instruments.amfi_code),
                        amc = COALESCE(excluded.amc, instruments.amc),
                        category = COALESCE(excluded.category, instruments.category),
                        sub_category = COALESCE(excluded.sub_category, instruments.sub_category),
                        plan_type = COALESCE(excluded.plan_type, instruments.plan_type)
                    """,
                    (
                        inst_kind,
                        primary_isin,
                        r.amfi_code,
                        r.scheme_name,
                        r.amc,
                        r.category,
                        r.sub_category,
                        r.plan_type,
                        r.option_type,
                    ),
                )
                if cur.lastrowid:
                    matched_id = int(cur.lastrowid)
                else:
                    matched_id = int(
                        conn.execute(
                            "SELECT id FROM instruments WHERE isin = ?", (primary_isin,)
                        ).fetchone()["id"]
                    )
                if primary_isin:
                    existing_by_isin[primary_isin] = matched_id
                existing_by_amfi[r.amfi_code] = matched_id
                schemes_upserted += 1
            else:
                conn.execute(
                    """
                    UPDATE instruments SET
                        amfi_code = COALESCE(amfi_code, ?),
                        amc = COALESCE(amc, ?),
                        category = COALESCE(category, ?),
                        sub_category = COALESCE(sub_category, ?),
                        plan_type = COALESCE(plan_type, ?)
                    WHERE id = ?
                    """,
                    (r.amfi_code, r.amc, r.category, r.sub_category, r.plan_type, matched_id),
                )

            if matched_id in matter:
                conn.execute(
                    """
                    INSERT INTO prices (instrument_id, as_of, source, price, currency)
                    VALUES (?, ?, 'amfi_nav', ?, 'INR')
                    ON CONFLICT(instrument_id, as_of, source) DO UPDATE SET
                        price = excluded.price
                    """,
                    (matched_id, r.nav_date.isoformat(), str(r.nav)),
                )
                prices_upserted += 1

            basis = _classify_basis(r.category, r.sub_category, r.scheme_name)
            conn.execute(
                """
                INSERT INTO scheme_classification (instrument_id, effective_from, basis, source)
                VALUES (?, '1990-01-01', ?, 'amfi_nav')
                ON CONFLICT(instrument_id, effective_from) DO NOTHING
                """,
                (matched_id, basis),
            )

    # The NAV date of the file (latest date in it); some schemes in it carry older NAVs.
    data_date = max((r.nav_date for r in parsed), default=None)
    return {
        "parsed_rows": len(parsed),
        "schemes_upserted": schemes_upserted,
        "prices_upserted": prices_upserted,
        "data_date": data_date.isoformat() if data_date else None,
    }
