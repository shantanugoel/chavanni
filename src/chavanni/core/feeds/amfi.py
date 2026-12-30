"""AMFI NAVAll.txt bulk daily feed parser and database sync."""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

import httpx

from chavanni.core.clock import today_ist
from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.isin_history import isin_map, resolve_isin_id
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
    plan_type: str | None  # None when neither the Plan column nor the name says
    option_type: str
    listed_plan: str | None  # from the Plan column only, never read from the name


def _infer_plan_option(name: str) -> tuple[str | None, str]:
    low = name.lower()
    plan = "direct" if "direct" in low else ("regular" if "regular" in low else None)
    option = "idcw" if ("idcw" in low or "dividend" in low) else "growth"
    return plan, option


_VALID_HEADING_RE = re.compile(
    r"^(?:Open Ended Schemes|Close Ended Schemes|Interval Fund Schemes)\(([^;]*)\)$", re.I
)


_UNREADABLE_RE = re.compile(r"[\x00-\x08\x0e-\x1f\ufffd]")


def _fund_houses(lines: list[str]) -> set[str]:
    """The lines that are a fund house's name. Every one says "Mutual Fund", and no heading does.

    What is left of a damaged heading can run into the name below it ("OpDFC Mutual Fund"). Most houses
    are listed under many headings, and the first seven characters of an ISIN are the house's own
    code. So a name seen only once is taken as damaged when it ends with another house's name, or when
    the funds below it have the code of another house.
    """
    times: Counter[str] = Counter()
    codes: dict[str, set[str]] = defaultdict(set)
    house: str | None = None
    for line in lines:
        parts = [p.strip() for p in line.split(";")]
        if _is_whole_row(parts):
            if house is not None:
                codes[house].update(isin[:7] for isin in parts[1:3] if len(isin) == 12)
            continue
        low = line.lower()
        is_name = (
            len(parts) == 1
            and "mutual fund" in low
            and "scheme" not in low
            and not low.startswith(("open", "close", "interval"))
            and not _UNREADABLE_RE.search(line)
        )
        house = line if is_name else None
        if is_name:
            times[line] += 1
    return {
        name
        for name, seen in times.items()
        if seen > 1
        or not any(
            name != other and (name.endswith(other) or codes[name] & codes[other])
            for other in times
        )
    }


def _nav_date(text: str) -> date | None:
    try:
        return datetime.strptime(text, "%d-%b-%Y").date()
    except ValueError:
        return None


def _is_whole_row(parts: list[str]) -> bool:
    """A scheme row with nothing missing and nothing joined to it: 8 columns (6 in the older format),
    a numeric code first and a date last."""
    return len(parts) in (6, 8) and parts[0].isdigit() and _nav_date(parts[-1]) is not None


def _heading_category(line: str) -> tuple[str | None, str | None]:
    """(category, sub-category) of a heading line; (None, None) for one that can't be read."""
    match = _VALID_HEADING_RE.match(line)
    category, _, sub_category = (match.group(1) if match else "").partition(" - ")
    return category.strip() or None, (sub_category.strip() or None) if category.strip() else None


def parse_nav_all(
    text: str, *, stats: dict[str, int] | None = None
) -> list[AmfiRow]:
    """Parse AMFI NAVAll.txt text into structured rows.

    A category holds until the next line that is not a whole scheme row or a fund house's name. Any
    such line is taken as a heading, and one that can't be read clears the category: the funds below
    a damaged heading (also one joined to the row before it) must never get the category of the
    heading before it.
    """
    rows: list[AmfiRow] = []
    cur_category: str | None = None
    cur_sub_category: str | None = None
    cur_amc: str | None = None
    lines = [line for raw_line in text.splitlines() if (line := raw_line.strip())]
    houses = _fund_houses(lines)

    for line in lines:
        parts = [p.strip() for p in line.split(";")]
        if not _is_whole_row(parts):
            if line in houses:
                cur_amc = line
            else:
                cur_category, cur_sub_category = _heading_category(line)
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
            if "regular" in plan_low and opt_low == "direct":
                plan_type = None  # the row contradicts itself: AMFI lists HSBC Liquid Fund Direct so
            elif "regular" in plan_low:
                plan_type = "regular"
            elif "direct" in plan_low:
                plan_type = "direct"
            else:
                plan_type = None  # not guessed: "Regular Saving Fund" is a name, not a plan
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

        if not (isin_g or isin_r):
            continue
        try:
            from chavanni.core.ledger.mutations import parse_event_decimal

            nav = parse_event_decimal("NAV", nav_str)
            # A written-off segregated portfolio publishes a NAV of 0.00000 every day, and that is
            # the scheme's real price: it values the holding at zero instead of leaving it unpriced
            # forever (#588). Only a negative NAV is impossible.
            if nav < Decimal("0"):
                continue
        except (ValueError, InvalidOperation):
            continue
        nav_date = _nav_date(date_str)
        if nav_date is None:
            continue
        if nav_date > today_ist():
            if stats is not None:
                stats["future_dated_rows_skipped"] = (
                    stats.get("future_dated_rows_skipped", 0) + 1
                )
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
                listed_plan=plan_type if len(parts) >= 8 else None,
            )
        )
    return rows


def _with_amfi_name(metadata: str | None, scheme_name: str) -> str:
    """Metadata JSON carrying AMFI's official scheme name without replacing other keys."""
    try:
        meta = json.loads(metadata or "{}")
    except (TypeError, ValueError):
        meta = {}
    if not isinstance(meta, dict):
        meta = {}
    meta["amfi_name"] = scheme_name
    return json.dumps(meta, ensure_ascii=False, sort_keys=True)


def sync_amfi_nav(
    conn: sqlite3.Connection,
    http: httpx.Client | None = None,
    *,
    raw_text: str | None = None,
) -> dict[str, object]:
    """Download bulk AMFI NAVAll.txt: keep the full catalogue, store prices only for instruments that matter.

    AMFI's official scheme name is saved in each instrument's metadata (the displayed name is left
    alone). The category is always the file's: one under a heading that can't be read loses the saved
    category, so its tax class is a guess until the next good file. A scheme with two ISINs updates every instrument matching either ISIN; instruments are
    never merged.
    """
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

    stats: dict[str, int] = {"future_dated_rows_skipped": 0}
    parsed = parse_nav_all(raw_text, stats=stats)
    if not parsed:
        raise ValueError(
            "The AMFI NAV file has no usable rows; the source may be showing a maintenance page."
        )
    existing_by_isin: dict[str, list[int]] = defaultdict(list)
    existing_meta: dict[int, str | None] = {}
    for code, r in isin_map(conn).items():
        existing_by_isin[code].append(int(r["id"]))
        existing_meta[int(r["id"])] = r["metadata"]
    existing_by_amfi: dict[str, list[int]] = defaultdict(list)
    without_isin: set[int] = set()
    for r in conn.execute(
        "SELECT id, amfi_code, isin FROM instruments "
        "WHERE amfi_code IS NOT NULL"
    ):
        if r["amfi_code"]:
            existing_by_amfi[r["amfi_code"]].append(int(r["id"]))
            if not r["isin"]:
                without_isin.add(int(r["id"]))

    prices_upserted = 0
    schemes_upserted = 0

    def _put_price(inst_id: int, r: AmfiRow, matter: frozenset[int]) -> None:
        nonlocal prices_upserted
        if inst_id not in matter:
            return
        conn.execute(
            """
            INSERT INTO prices (instrument_id, as_of, source, price, currency)
            VALUES (?, ?, 'amfi_nav', ?, 'INR')
            ON CONFLICT(instrument_id, as_of, source) DO UPDATE SET
                price = excluded.price
            """,
            (inst_id, r.nav_date.isoformat(), str(r.nav)),
        )
        prices_upserted += 1

    with write_tx(conn):
        matter = instruments_that_matter(conn).priced
        for r in parsed:
            isins = [x for x in (r.isin_growth, r.isin_reinvest) if x]
            matched_ids: list[int] = []
            for code in isins:
                for iid in existing_by_isin.get(code, ()):
                    if iid not in matched_ids:
                        matched_ids.append(iid)
            matched_by_isin = bool(matched_ids)
            if not matched_ids:
                for iid in existing_by_amfi.get(r.amfi_code, ()):
                    if iid not in matched_ids:
                        matched_ids.append(iid)

            primary_isin = r.isin_growth or r.isin_reinvest
            if not matched_ids:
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
                        category, sub_category, plan_type, option_type, currency, metadata
                    ) VALUES (?, ?, ?, 'AMFI', ?, ?, ?, ?, ?, ?, 'INR', ?)
                    ON CONFLICT(isin) DO UPDATE SET
                        amfi_code = COALESCE(excluded.amfi_code, instruments.amfi_code),
                        amc = COALESCE(instruments.amc, excluded.amc),
                        category = excluded.category,
                        sub_category = excluded.sub_category,
                        plan_type = COALESCE(instruments.plan_type, excluded.plan_type)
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
                        _with_amfi_name(None, r.scheme_name),
                    ),
                )
                if cur.lastrowid:
                    matched_ids = [int(cur.lastrowid)]
                else:
                    resolved = resolve_isin_id(conn, primary_isin)
                    matched_ids = [resolved] if resolved is not None else []
                for iid in matched_ids:
                    existing_meta[iid] = _with_amfi_name(None, r.scheme_name)
                schemes_upserted += 1
                matched_by_isin = True  # the fund just added has this row's ISIN

            for iid in matched_ids:
                scheme_clean = (r.scheme_name or "").strip()
                if scheme_clean:
                    conn.execute(
                        """
                        UPDATE instruments SET
                            amfi_code = COALESCE(?, amfi_code),
                            amc = COALESCE(amc, ?),
                            category = ?,
                            sub_category = ?,
                            plan_type = COALESCE(plan_type, ?),
                            metadata = json_set(
                                COALESCE(NULLIF(trim(metadata), ''), '{}'),
                                '$.amfi_name',
                                ?
                            )
                        WHERE id = ?
                        """,
                        (
                            r.amfi_code,
                            r.amc,
                            r.category,
                            r.sub_category,
                            r.plan_type,
                            scheme_clean,
                            iid,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE instruments SET
                            amfi_code = COALESCE(?, amfi_code),
                            amc = COALESCE(amc, ?),
                            category = ?,
                            sub_category = ?,
                            plan_type = COALESCE(plan_type, ?)
                        WHERE id = ?
                        """,
                        (
                            r.amfi_code,
                            r.amc,
                            r.category,
                            r.sub_category,
                            r.plan_type,
                            iid,
                        ),
                    )
                # The saved plan is a guess when the statement's name gave none, so use AMFI's. Not on
                # a code match: a saved AMFI code can be another plan's.
                if matched_by_isin and r.plan_type:
                    conn.execute(
                        "UPDATE instruments SET plan_type = ? "
                        "WHERE id = ? AND kind = 'mutual_fund' AND name NOT LIKE '%direct%'",
                        (r.plan_type, iid),
                    )
                # What AMFI itself says, kept apart from the saved plan, which may be a guess, and with
                # the ISIN it was read for, because a later statement can give the fund another one.
                if matched_by_isin or iid in without_isin:
                    conn.execute(
                        "UPDATE instruments SET metadata = json_patch("
                        "json_remove(COALESCE(NULLIF(trim(metadata), ''), '{}'), '$.amfi_plan'), "
                        "CASE WHEN ?1 IS NULL THEN '{}' "
                        "ELSE json_object('amfi_plan', json_object('isin', isin, 'plan', ?1)) END) "
                        "WHERE id = ?2",
                        (r.listed_plan, iid),
                    )
                if scheme_clean:
                    existing_meta[iid] = _with_amfi_name(existing_meta.get(iid), scheme_clean)
                _put_price(iid, r, matter)

            for code in isins:
                for iid in matched_ids:
                    if iid not in existing_by_isin[code]:
                        existing_by_isin[code].append(iid)
            for iid in matched_ids:
                if iid not in existing_by_amfi[r.amfi_code]:
                    existing_by_amfi[r.amfi_code].append(iid)

    # The NAV date of the file (latest date in it); some schemes in it carry older NAVs.
    data_date = max((r.nav_date for r in parsed), default=None)
    return {
        "parsed_rows": len(parsed),
        "schemes_upserted": schemes_upserted,
        "prices_upserted": prices_upserted,
        "data_date": data_date.isoformat() if data_date else None,
        "future_dated_rows_skipped": stats["future_dated_rows_skipped"],
    }
