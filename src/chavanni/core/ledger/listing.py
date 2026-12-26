"""User answers about what an instrument is, stored on the instrument (issue #327).

`metadata['indian_listed']` answers 'Is this listed in India?' and `metadata['company_share']`
whether a foreign holding is a company share, not an ETF or fund (absent when unanswered). Writes use SQLite `json_set` / `json_remove` inside a transaction so concurrent
metadata updates (such as AMFI scheme names) are preserved, and propagate to every instrument
in an ISIN-link group so both `load_ledger` and feed queries see the same answer.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from typing import Any

from chavanni.core.db.connect import write_tx
from chavanni.core.ledger.isin_history import instrument_group_ids
from chavanni.core.ledger.models import effective_instrument_kind, normalize_currency
from chavanni.core.tax.fund_class import (
    COMPANY_SHARE_METADATA_KEY,
    INDIAN_LISTED_METADATA_KEY,
    LISTING_STATUS_NOT_APPLICABLE,
    indian_listed_answer,
    is_indian_share_or_etf_isin,
    listing_status,
    valid_isin,
)


def _json_obj(raw: object) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        parsed = json.loads(str(raw))
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def _normalize_ticker(value: str | None) -> str:
    text = (value or "").strip().upper()
    for suffix in ("-EQ", "-BE", ".NS", ".BO"):
        if text.endswith(suffix):
            text = text[: -len(suffix)]
    return text


def indian_ticker_matches(
    conn: sqlite3.Connection,
    ticker: str | None,
    *,
    kind: str | None = None,
) -> list[dict[str, Any]]:
    """Return Indian-ISIN equities/ETFs matching `ticker` (hint only, never proof of listing)."""
    norm = _normalize_ticker(ticker)
    if not norm:
        return []
    rows = conn.execute(
        """
        SELECT id, kind, isin, ticker, exchange, name, metadata
        FROM instruments
        WHERE kind IN ('equity', 'etf')
          AND isin IS NOT NULL
          AND trim(isin) != ''
          AND ticker IS NOT NULL
          AND trim(ticker) != ''
        ORDER BY id
        """
    ).fetchall()
    out: list[dict[str, Any]] = []
    seen_isins: set[str] = set()
    for r in rows:
        if _normalize_ticker(r["ticker"]) != norm:
            continue
        code = valid_isin(r["isin"])
        if code is None or not is_indian_share_or_etf_isin(code):
            continue
        meta = _json_obj(r["metadata"])
        if indian_listed_answer(meta) is False:
            continue
        if kind and str(r["kind"]) != kind:
            eff = effective_instrument_kind(
                kind=str(r["kind"]),
                isin=code,
                ticker=r["ticker"],
                name=str(r["name"] or ""),
                metadata=meta,
            )
            if eff != kind:
                continue
        if code in seen_isins:
            continue
        seen_isins.add(code)
        out.append(
            {
                "id": int(r["id"]),
                "name": str(r["name"] or ""),
                "isin": code,
                "ticker": str(r["ticker"] or ""),
                "exchange": str(r["exchange"] or "NSE"),
                "kind": str(r["kind"]),
            }
        )
    return out


def _validate_listing_target(
    row: sqlite3.Row,
    indian_listed: bool | None,
) -> tuple[str, dict[str, Any]]:
    meta = _json_obj(row["metadata"])
    eff_kind = effective_instrument_kind(
        kind=str(row["kind"]),
        isin=row["isin"],
        ticker=row["ticker"],
        name=str(row["name"] or ""),
        category=row["category"],
        sub_category=row["sub_category"],
        metadata=meta,
    )
    row_currency = str(row["currency"] or "INR").strip().upper() or "INR"
    base_status = listing_status(
        row["kind"],
        row["isin"],
        metadata={},
        effective_kind=eff_kind,
        amfi_code=row["amfi_code"],
        currency=row_currency,
    )
    if base_status == LISTING_STATUS_NOT_APPLICABLE:
        raise ValueError("Indian listing status applies only to shares and ETFs.")
    if indian_listed is True:
        if row_currency != "INR":
            raise ValueError(
                f"Currency {row_currency} is not INR, so this share cannot be marked listed in India."
            )
        code = valid_isin(row["isin"])
        if code is not None and not is_indian_share_or_etf_isin(code):
            raise ValueError(
                f"ISIN {code} is not an Indian share or ETF ISIN, so it cannot be marked listed in India."
            )
    return eff_kind, meta


def _write_answer(
    conn: sqlite3.Connection, key: str, answer: bool | None, group_ids: Sequence[int]
) -> None:
    for target_id in group_ids:
        if answer is None:
            conn.execute(
                """
                UPDATE instruments
                SET metadata = json_remove(
                    COALESCE(NULLIF(trim(metadata), ''), '{}'),
                    ?
                )
                WHERE id = ?
                """,
                (f"$.{key}", target_id),
            )
        else:
            conn.execute(
                """
                UPDATE instruments
                SET metadata = json_set(
                    COALESCE(NULLIF(trim(metadata), ''), '{}'),
                    ?,
                    json(?)
                )
                WHERE id = ?
                """,
                (f"$.{key}", "true" if answer else "false", target_id),
            )


def set_company_share_batch(
    conn: sqlite3.Connection, answers: Sequence[tuple[int, bool | None]]
) -> None:
    """Save or clear whether foreign shares are company shares (False for an ETF or fund)."""
    with write_tx(conn):
        for instrument_id, company_share in answers:
            row = conn.execute(
                "SELECT kind, currency FROM instruments WHERE id = ?", (instrument_id,)
            ).fetchone()
            if row is None:
                raise LookupError(f"Instrument {instrument_id} not found.")
            if row["kind"] != "equity" or normalize_currency(row["currency"]) == "INR":
                raise ValueError("This question is only for shares in a foreign currency.")
            group = instrument_group_ids(conn, instrument_id) or (instrument_id,)
            _write_answer(conn, COMPANY_SHARE_METADATA_KEY, company_share, group)


def _apply_one(
    conn: sqlite3.Connection,
    instrument_id: int,
    indian_listed: bool | None,
    group_ids: tuple[int, ...],
) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT id, kind, isin, amfi_code, ticker, exchange, name, category, sub_category,
               currency, metadata
        FROM instruments WHERE id = ?
        """,
        (instrument_id,),
    ).fetchone()
    if row is None:
        raise LookupError(f"Instrument {instrument_id} not found.")
    eff_kind, meta = _validate_listing_target(row, indian_listed)
    _write_answer(conn, INDIAN_LISTED_METADATA_KEY, indian_listed, group_ids)
    updated_meta = dict(meta)
    if indian_listed is None:
        updated_meta.pop(INDIAN_LISTED_METADATA_KEY, None)
    else:
        updated_meta[INDIAN_LISTED_METADATA_KEY] = indian_listed
    status = listing_status(
        row["kind"],
        row["isin"],
        metadata=updated_meta,
        effective_kind=eff_kind,
        amfi_code=row["amfi_code"],
        currency=row["currency"],
    )
    return {
        "instrument_id": int(row["id"]),
        "name": str(row["name"] or ""),
        "isin": row["isin"],
        "ticker": row["ticker"],
        "indian_listed": indian_listed,
        "listing_status": status,
        "group_ids": list(group_ids),
    }


def set_indian_listed(
    conn: sqlite3.Connection,
    instrument_id: int,
    indian_listed: bool | None,
) -> dict[str, Any]:
    """Save or clear the user's Indian-listing answer across the instrument's ISIN-link group."""
    return set_indian_listed_batch(conn, [(instrument_id, indian_listed)])[0]


def set_indian_listed_batch(
    conn: sqlite3.Connection,
    answers: Sequence[tuple[int, bool | None]],
) -> list[dict[str, Any]]:
    """Atomically save Indian-listing answers for one or more instruments."""
    if not answers:
        return []
    results: list[dict[str, Any]] = []
    newly_listed_ids: list[int] = []
    with write_tx(conn):
        for instrument_id, indian_listed in answers:
            group = tuple(instrument_group_ids(conn, int(instrument_id))) or (int(instrument_id),)
            res = _apply_one(conn, int(instrument_id), indian_listed, group)
            results.append(res)
            if indian_listed is True:
                newly_listed_ids.extend(group)
    if newly_listed_ids:
        from chavanni.core.feeds.immediate import clear_attempted_instruments

        clear_attempted_instruments(conn, newly_listed_ids)
    return results
