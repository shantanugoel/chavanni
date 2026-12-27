"""Built-in replaceable corporate-action proposer (`builtin:corporate_actions`).

Reads ONLY stored `corporate_action_feed`, `prices`, `instruments`, `instrument_links`, and the
ledger replay. Submits strictly through #212's `enqueue_change_set` with zero direct writes to
`corporate_actions`. Can be disabled in Settings -> Extensions so any external MCP agent can
replace it cleanly.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Any

from chavanni.core.alerts import close_review_item_alert
from chavanni.core.change_sets import all_ops_already_recorded, change_set_dedup_key
from chavanni.core.clock import now_utc, today_ist
from chavanni.core.db.connect import write_tx
from chavanni.core.feeds.ca_ratios import match_price_ratio
from chavanni.core.feeds.corporate_actions_nse import ticker_is_another_companys
from chavanni.core.feeds.corporate_actions_sync import BUILTIN_CA_PROPOSER_ENABLED_KEY
from chavanni.core.ledger.engine import load_ledger, replay_checkpoints
from chavanni.core.ledger.isin_history import (
    canonical_instrument_id,
    clean_isin,
    resolve_isin_id,
    resolve_isin_row,
    valid_isin_format,
)
from chavanni.core.ledger.models import ZERO
from chavanni.core.review_queue import enqueue_change_set

PRODUCER = "builtin:corporate_actions"
PRODUCER_LABEL = "Built-in corporate-action proposer"

# Strict official NSE purpose parsers (zero silent guessing).
_BONUS_RATIO_RE = re.compile(r"\bBONUS\s*(\d+)\s*:\s*(\d+)\b", re.IGNORECASE)
_FV_SPLIT_RE = re.compile(
    r"\b(?:FV\s*SPLT|(?:FACE\s+VALUE\s+SPLIT(?:\s*\(SUB-?DIVISION\))?|SUB[-\s]?DIVISION|"
    r"CONSOLIDATION)\b)"
    r".*?(?:FRM|FROM)\s*(?:RS\.?|RE\.?|INR)?\s*(\d+(?:\.\d+)?)\s*/?-?"
    r"(?:\s*(?:PER\s+SHARE|EACH))?\s*TO\s*(?:RS\.?|RE\.?|INR)?\s*(\d+(?:\.\d+)?)\b",
    re.IGNORECASE,
)
# "CNSLDATNRE1 TO RS10": shares with a face value of ₹1 become shares of ₹10.
_CONSOLIDATION_RE = re.compile(
    r"\bCNSLDATN\s*(?:FRM|FROM)?\s*(?:RS|RE)\.?\s*(\d+(?:\.\d+)?)\s*/?-?"
    r"\s*TO\s*(?:RS|RE)\.?\s*(\d+(?:\.\d+)?)\b",
    re.IGNORECASE,
)

_NOTICE_KIND_MAP: dict[str, str] = {
    "demerger": "DEMERGER",
    "merger": "MERGER",
    "rights": "RIGHTS",
    "capital_reduction": "CAPITAL_REDUCTION",
    "other_unparsed": "UNPARSEABLE",
}


@dataclass(frozen=True, slots=True)
class ParsedNsePurpose:
    split_ratio: tuple[str, str] | None = None
    bonus_ratio: tuple[str, str] | None = None
    unparseable: bool = False


def _reduce_ratio(num_val: Decimal, den_val: Decimal) -> tuple[str, str] | None:
    if num_val <= ZERO or den_val <= ZERO or num_val == den_val:
        return None
    f = Fraction(num_val) / Fraction(den_val)
    if f <= 0:
        return None
    return str(f.numerator), str(f.denominator)


def parse_nse_purpose(purpose: str, *, event_category: str) -> ParsedNsePurpose:
    """Strictly parse official NSE `bc` split/bonus ratios. Anything ambiguous -> unparseable."""
    text = " ".join((purpose or "").split())
    split_ratio: tuple[str, str] | None = None
    bonus_ratio: tuple[str, str] | None = None

    bm = _BONUS_RATIO_RE.search(text)
    if bm:
        try:
            b_num = Decimal(bm.group(1))
            b_den = Decimal(bm.group(2))
            if b_num > ZERO and b_den > ZERO:
                f = Fraction(b_num) / Fraction(b_den)
                bonus_ratio = (str(f.numerator), str(f.denominator))
        except (InvalidOperation, ZeroDivisionError):
            bonus_ratio = None

    sm = _FV_SPLIT_RE.search(text) or _CONSOLIDATION_RE.search(text)
    if sm:
        try:
            old_fv = Decimal(sm.group(1))
            new_fv = Decimal(sm.group(2))
            split_ratio = _reduce_ratio(old_fv, new_fv)
            if new_fv <= old_fv and re.search(r"CNSLDATN|CONSOLIDATION", text, re.IGNORECASE):
                split_ratio = None  # a consolidation can't lower the face value; don't guess
        except (InvalidOperation, ZeroDivisionError):
            split_ratio = None

    if event_category == "split_and_bonus":
        if split_ratio is None or bonus_ratio is None:
            return ParsedNsePurpose(split_ratio=split_ratio, bonus_ratio=bonus_ratio, unparseable=True)
        return ParsedNsePurpose(split_ratio=split_ratio, bonus_ratio=bonus_ratio, unparseable=False)
    if event_category == "split":
        if split_ratio is None:
            return ParsedNsePurpose(unparseable=True)
        return ParsedNsePurpose(split_ratio=split_ratio, unparseable=False)
    if event_category == "bonus":
        if bonus_ratio is None:
            return ParsedNsePurpose(unparseable=True)
        return ParsedNsePurpose(bonus_ratio=bonus_ratio, unparseable=False)
    return ParsedNsePurpose(unparseable=True)


def _only_record_date(row: sqlite3.Row) -> bool:
    """NSE gave no ex-date, and the row's `ex_date` is its record date."""
    return bool(json.loads(str(row["detail_json"] or "{}")).get("ex_date_from_record_date"))


def _drop_replaced_notices(
    conn: sqlite3.Connection, row: sqlite3.Row, *, isin: str, instrument_id: int, dates: set[str]
) -> None:
    """Resolve pending notices about `row` from before its kind or its ex-date was known."""
    kinds = {"UNPARSEABLE", _NOTICE_KIND_MAP.get(str(row["event_category"]), "UNPARSEABLE")}
    keys = [
        change_set_dedup_key(
            conn,
            [
                {
                    "op": "corporate_action_notice",
                    "notice_kind": kind,
                    "isin": isin,
                    "instrument_id": instrument_id,
                    "ex_date": day,
                    "purpose_text": str(row["raw_purpose"]),
                }
            ],
        )
        for kind in sorted(kinds)
        for day in sorted(dates)
    ]
    if not keys:
        return
    with write_tx(conn):
        for item in conn.execute(
            f"""
            SELECT id FROM review_items
            WHERE state = 'pending' AND producer = ? AND dedup_key IN ({",".join("?" * len(keys))})
            """,
            (PRODUCER, *keys),
        ).fetchall():
            _mark_replaced(conn, int(item["id"]))


def _mark_replaced(conn: sqlite3.Connection, item_id: int) -> None:
    now = now_utc().isoformat()
    conn.execute(
        """
        UPDATE review_items
        SET state = 'rejected', error = 'Replaced by a newer item', updated_at = ?, resolved_at = ?
        WHERE id = ?
        """,
        (now, now, item_id),
    )
    close_review_item_alert(conn, item_id)


def _replace_proposals_without_isin_change(
    conn: sqlite3.Connection, ops: list[dict[str, Any]], *, instrument_id: int
) -> None:
    """Resolve pending proposals with the same split or bonus as `ops` but not its ISIN change."""

    def actions(some_ops: list[dict[str, Any]]) -> list[tuple[str, str, Fraction]]:
        return sorted(
            (
                str(op.get("action_kind")),
                str(op.get("ex_date")),
                Fraction(str(op.get("ratio_num", "1"))) / Fraction(str(op.get("ratio_den", "1"))),
            )
            for op in some_ops
        )

    wanted = actions([op for op in ops if op["action_kind"] != "ISIN_CHANGE"])
    if not wanted or len(wanted) == len(ops):
        return
    with write_tx(conn):
        # The complete proposal isn't waiting if it was rejected before.
        if conn.execute(
            "SELECT 1 FROM review_items WHERE state = 'pending' AND dedup_key = ?",
            (change_set_dedup_key(conn, ops),),
        ).fetchone() is None:
            return
        for item in conn.execute(
            "SELECT id, payload_json FROM review_items WHERE kind = 'change_set' AND state = 'pending'"
        ).fetchall():
            options = json.loads(item["payload_json"]).get("options") or []
            if len(options) != 1:
                continue
            item_ops = options[0]["operations"]
            if any(op.get("op") != "corporate_action" for op in item_ops) or actions(item_ops) != wanted:
                continue
            if any(_op_instrument_id(conn, op) != instrument_id for op in item_ops):
                continue
            _mark_replaced(conn, int(item["id"]))


def _op_instrument_id(conn: sqlite3.Connection, op: dict[str, Any]) -> int | None:
    if op.get("instrument_id") is not None:
        return canonical_instrument_id(conn, int(op["instrument_id"]))
    return resolve_isin_id(conn, op.get("isin"))


def _notice_name(notice_kind: str, row: sqlite3.Row) -> str:
    known = {
        "split": "Split or consolidation",
        "bonus": "Bonus",
        "split_and_bonus": "Split and bonus",
        "other_unparsed": "Corporate action",
    }
    return known.get(str(row["event_category"])) or notice_kind.replace("_", " ").title()


def _retry_key(prefix: str, payload: Any) -> str:
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    return f"{prefix}:{digest}"


def _price_ratio_on_ex_date(
    conn: sqlite3.Connection,
    canon_inst_id: int,
    ex_date_iso: str,
    feed_rows: list[sqlite3.Row],
) -> tuple[Decimal, Decimal, Decimal] | None:
    """Return `(prev_close, close_price, observed_multiplier)` for `ex_date` if available."""
    from chavanni.core.ledger.isin_history import instrument_group_ids

    group_ids = instrument_group_ids(conn, canon_inst_id) or (canon_inst_id,)
    ph = ",".join("?" for _ in group_ids)
    prow = conn.execute(
        f"""
        SELECT price, prev_close FROM prices
        WHERE instrument_id IN ({ph}) AND as_of = ?
          AND prev_close IS NOT NULL
          AND upper(trim(coalesce(currency, 'INR'))) = 'INR'
        ORDER BY CASE source WHEN 'nse_bhavcopy' THEN 1 WHEN 'bse_bhavcopy' THEN 2 ELSE 3 END ASC
        LIMIT 1
        """,
        (*group_ids, ex_date_iso),
    ).fetchone()
    if prow is not None:
        try:
            cls = Decimal(str(prow["price"]))
            prv = Decimal(str(prow["prev_close"]))
            if cls > ZERO and prv > ZERO:
                return prv, cls, prv / cls
        except InvalidOperation:
            pass
    for fr in feed_rows:
        if str(fr["trade_date"]) == ex_date_iso and fr["prev_close"] and fr["close_price"]:
            try:
                prv = Decimal(str(fr["prev_close"]))
                cls = Decimal(str(fr["close_price"]))
                if cls > ZERO and prv > ZERO:
                    return prv, cls, prv / cls
            except InvalidOperation:
                continue
    return None


def _expected_multiplier(ops: list[dict[str, Any]]) -> Decimal | None:
    mult = Decimal("1")
    has_ratio = False
    for op in ops:
        kind = str(op.get("action_kind") or "")
        if kind == "SPLIT":
            num = Decimal(str(op["ratio_num"]))
            den = Decimal(str(op["ratio_den"]))
            if den > ZERO and num > ZERO:
                mult *= num / den
                has_ratio = True
        elif kind == "BONUS":
            num = Decimal(str(op["ratio_num"]))
            den = Decimal(str(op["ratio_den"]))
            if den > ZERO and num > ZERO:
                mult *= (num + den) / den
                has_ratio = True
    return mult if has_ratio else None


def _resolve_feed_row_instrument(
    conn: sqlite3.Connection, row: sqlite3.Row
) -> tuple[int, str, str] | None:
    """Resolve a feed row to `(canonical_instrument_id, canonical_isin, display_name)`."""
    raw_isin = str(row["isin"] or "").strip().upper()
    inst_row: sqlite3.Row | None = None
    if raw_isin and valid_isin_format(raw_isin):
        inst_row = resolve_isin_row(conn, raw_isin)
        if inst_row is None:
            # Not a share in this ledger. One with the same ticker can be another company's.
            return None
    if inst_row is None and row["symbol"]:
        from chavanni.core.tax.fund_class import indian_listed_answer, is_indian_isin

        sym = str(row["symbol"]).strip().upper()
        matches = conn.execute(
            """
            SELECT * FROM instruments
            WHERE upper(trim(coalesce(ticker, ''))) = ?
              AND kind IN ('equity', 'etf')
            """,
            (sym,),
        ).fetchall()
        canon_ids: set[int] = set()
        for m in matches:
            if not is_indian_isin(m["isin"]) or ticker_is_another_companys(conn, sym, m["isin"]):
                continue
            try:
                meta = json.loads(m["metadata"] or "{}")
            except (TypeError, ValueError):
                meta = {}
            if indian_listed_answer(meta if isinstance(meta, dict) else {}) is False:
                continue
            canon_ids.add(canonical_instrument_id(conn, int(m["id"])))
        if len(canon_ids) == 1:
            cid = next(iter(canon_ids))
            inst_row = conn.execute("SELECT * FROM instruments WHERE id = ?", (cid,)).fetchone()
    if inst_row is None:
        return None
    canon_id = canonical_instrument_id(conn, int(inst_row["id"]))
    crow = conn.execute("SELECT id, isin, name, ticker FROM instruments WHERE id = ?", (canon_id,)).fetchone()
    if crow is None or not crow["isin"]:
        return None
    return canon_id, clean_isin(str(crow["isin"])), str(crow["name"] or crow["ticker"] or crow["isin"])


def _row_evidence(row: sqlite3.Row) -> dict[str, str]:
    ev: dict[str, str] = {
        "source": f"{row['exchange']} {row['source_file']}",
        "quote": str(row["raw_purpose"] or f"{row['event_category']} on {row['ex_date']}")[:1000],
    }
    url = str(row["source_url"] or "").strip()
    if url.startswith(("http://", "https://")):
        ev["url"] = url
    return ev


def _classify_receipt(conn: sqlite3.Connection, receipt: Any) -> str:
    """Return 'created', 'already_in_inbox', or 'skipped' for a proposer submission receipt."""
    row = conn.execute(
        "SELECT status, review_item_id FROM review_submissions WHERE id = ?",
        (receipt.submission_id,),
    ).fetchone()
    if row is None:
        return "already_in_inbox" if getattr(receipt, "deduplicated", False) else "created"
    status = str(row["status"])
    if status in ("already_recorded", "suppressed_rejected", "already_imported", "auto_applied"):
        return "skipped"
    if getattr(receipt, "deduplicated", False) or status == "merged":
        return "already_in_inbox"
    if status == "queued" and row["review_item_id"] is not None:
        return "created"
    return "skipped"


def run_corporate_action_proposer(
    conn: sqlite3.Connection,
    *,
    as_of: date | None = None,
) -> dict[str, Any]:
    """Read stored `corporate_action_feed` rows and enqueue proposals for held shares.

    Enforces `builtin_ca_proposer_enabled == 'true'` at the execution boundary.
    """
    from chavanni.core.settings import get_app_settings

    if get_app_settings(conn).get(BUILTIN_CA_PROPOSER_ENABLED_KEY, "true") != "true":
        return {
            "skipped": True,
            "reason": "Built-in corporate-action proposer is off in Settings -> Extensions.",
            "proposals_submitted": 0,
            "notices_submitted": 0,
            "proposals_created": 0,
            "notices_created": 0,
            "proposals_deduplicated": 0,
            "notices_deduplicated": 0,
        }

    effective_as_of = as_of or today_ist()
    feed_rows = conn.execute(
        """
        SELECT * FROM corporate_action_feed
        WHERE ex_date <= ?
        ORDER BY ex_date ASC, id ASC
        """,
        (effective_as_of.isoformat(),),
    ).fetchall()
    if not feed_rows:
        return {
            "skipped": False,
            "as_of": effective_as_of.isoformat(),
            "feed_rows_scanned": 0,
            "proposals_submitted": 0,
            "notices_submitted": 0,
            "proposals_created": 0,
            "notices_created": 0,
            "proposals_deduplicated": 0,
            "notices_deduplicated": 0,
        }

    # Resolve candidate rows to canonical instruments and collect required pre-ex checkpoint dates.
    resolved_rows: list[tuple[int, str, str, date, sqlite3.Row]] = []
    checkpoint_dates: set[date] = set()
    for r in feed_rows:
        res = _resolve_feed_row_instrument(conn, r)
        if res is None:
            continue
        canon_id, canon_isin, inst_name = res
        try:
            ex_d = date.fromisoformat(str(r["ex_date"])[:10])
        except ValueError:
            continue
        if ex_d > effective_as_of:
            continue
        resolved_rows.append((canon_id, canon_isin, inst_name, ex_d, r))
        checkpoint_dates.add(ex_d - timedelta(days=1))

    if not resolved_rows:
        return {
            "skipped": False,
            "as_of": effective_as_of.isoformat(),
            "feed_rows_scanned": len(feed_rows),
            "proposals_submitted": 0,
            "notices_submitted": 0,
            "proposals_created": 0,
            "notices_created": 0,
            "proposals_deduplicated": 0,
            "notices_deduplicated": 0,
        }

    # Replay across ALL live accounts (including manual holdings with owner_pan=None).
    sorted_dates = sorted(checkpoint_dates)
    date_to_idx = {d: idx for idx, d in enumerate(sorted_dates)}
    ledger = load_ledger(conn, as_of=effective_as_of)
    checkpoints = replay_checkpoints(ledger, sorted_dates)

    def _held_before_ex(canon_id: int, ex_d: date) -> bool:
        prior_d = ex_d - timedelta(days=1)
        idx = date_to_idx.get(prior_d)
        if idx is None:
            return False
        total = ZERO
        for (_aid, iid), ck_list in checkpoints.items():
            if iid == canon_id and idx < len(ck_list):
                units, _cost, _val, _known_cost, pending_u = ck_list[idx]
                total += units + pending_u
        return total > ZERO

    # Single event grouping pass by (canon_inst_id, ex_date).
    groups: dict[tuple[int, date], list[tuple[str, str, sqlite3.Row]]] = {}
    for canon_id, canon_isin, inst_name, ex_d, r in resolved_rows:
        if not _held_before_ex(canon_id, ex_d):
            continue
        groups.setdefault((canon_id, ex_d), []).append((canon_isin, inst_name, r))

    proposals_submitted = 0
    notices_submitted = 0
    proposals_created = 0
    notices_created = 0
    proposals_deduplicated = 0
    notices_deduplicated = 0

    def _record_proposal(receipt: Any) -> None:
        nonlocal proposals_submitted, proposals_created, proposals_deduplicated
        proposals_submitted += 1
        outcome = _classify_receipt(conn, receipt)
        if outcome == "created":
            proposals_created += 1
        elif outcome == "already_in_inbox":
            proposals_deduplicated += 1

    def _record_notice(receipt: Any) -> None:
        nonlocal notices_submitted, notices_created, notices_deduplicated
        notices_submitted += 1
        outcome = _classify_receipt(conn, receipt)
        if outcome == "created":
            notices_created += 1
        elif outcome == "already_in_inbox":
            notices_deduplicated += 1

    for (canon_id, ex_d), items in sorted(groups.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        canon_isin = items[0][0]
        inst_name = items[0][1]
        ex_iso = ex_d.isoformat()
        nse_rows = [r for _isin, _nm, r in items if str(r["source"]) == "nse_pr_bc"]
        bse_rows = [r for _isin, _nm, r in items if str(r["source"]) == "bse_bhavcopy"]

        # 1. Process official NSE rows first (grouped in one pass for same-day split+bonus+ISIN).
        nse_split: tuple[str, str] | None = None
        nse_bonus: tuple[str, str] | None = None
        nse_new_isin: str | None = None
        nse_record_date: str | None = None
        nse_exec_evidence: list[dict[str, str]] = []
        nse_exec_rows: list[sqlite3.Row] = []
        nse_notice_rows: list[tuple[str, sqlite3.Row]] = []

        for r in nse_rows:
            cat = str(r["event_category"])
            if _only_record_date(r):
                nse_notice_rows.append((_NOTICE_KIND_MAP.get(cat, "UNPARSEABLE"), r))
                continue
            if cat in ("split", "bonus", "split_and_bonus"):
                parsed = parse_nse_purpose(str(r["raw_purpose"]), event_category=cat)
                if parsed.unparseable:
                    nse_notice_rows.append(("UNPARSEABLE", r))
                    continue
                if parsed.split_ratio is not None:
                    nse_split = parsed.split_ratio
                if parsed.bonus_ratio is not None:
                    nse_bonus = parsed.bonus_ratio
                if r["new_isin"] and valid_isin_format(str(r["new_isin"])):
                    cand_new = clean_isin(str(r["new_isin"]))
                    if cand_new != canon_isin:
                        nse_new_isin = cand_new
                if r["record_date"] and not nse_record_date:
                    nse_record_date = str(r["record_date"])
                nse_exec_evidence.append(_row_evidence(r))
                nse_exec_rows.append(r)
            elif cat == "isin_change" and r["new_isin"]:
                cand_new = clean_isin(str(r["new_isin"]))
                if valid_isin_format(cand_new) and cand_new != canon_isin:
                    nse_new_isin = cand_new
                    nse_exec_evidence.append(_row_evidence(r))
                    nse_exec_rows.append(r)
            else:
                nkind = _NOTICE_KIND_MAP.get(cat, "OTHER")
                nse_notice_rows.append((nkind, r))

        # Standardize proposed op order: SPLIT -> BONUS -> ISIN_CHANGE (matching replay).
        nse_ops: list[dict[str, Any]] = []
        if nse_split is not None:
            op: dict[str, Any] = {
                "op": "corporate_action",
                "action_kind": "SPLIT",
                "isin": canon_isin,
                "ex_date": ex_iso,
                "ratio_num": nse_split[0],
                "ratio_den": nse_split[1],
            }
            if nse_record_date:
                op["record_date"] = nse_record_date
            nse_ops.append(op)
        if nse_bonus is not None:
            op = {
                "op": "corporate_action",
                "action_kind": "BONUS",
                "isin": canon_isin,
                "ex_date": ex_iso,
                "ratio_num": nse_bonus[0],
                "ratio_den": nse_bonus[1],
            }
            if nse_record_date:
                op["record_date"] = nse_record_date
            nse_ops.append(op)
        if nse_new_isin is not None:
            nse_ops.append(
                {
                    "op": "corporate_action",
                    "action_kind": "ISIN_CHANGE",
                    "isin": canon_isin,
                    "ex_date": ex_iso,
                    "new_isin": nse_new_isin,
                }
            )

        nse_covered_split_or_bonus = nse_split is not None or nse_bonus is not None
        nse_covered_isin_change = nse_new_isin is not None

        for r in nse_exec_rows:
            _drop_replaced_notices(
                conn,
                r,
                isin=canon_isin,
                instrument_id=canon_id,
                dates={ex_iso, str(r["record_date"] or ex_iso)},
            )
        if nse_ops:
            # Handle partially recorded compounds: submit only the missing compatible actions.
            remaining_ops = [op for op in nse_ops if not all_ops_already_recorded(conn, [op])]
            if remaining_ops:
                warnings: list[str] = []
                exp_mult = _expected_multiplier(nse_ops)
                px_info = _price_ratio_on_ex_date(conn, canon_id, ex_iso, nse_exec_rows)
                if exp_mult is not None and px_info is not None:
                    prv, cls, obs = px_info
                    if abs(obs - exp_mult) / exp_mult > Decimal("0.20"):
                        warnings.append(
                            f"Official NSE ratio implies {exp_mult.normalize():f}× units, but "
                            f"exchange prices moved from ₹{prv} to ₹{cls} ({obs:.2f}×). "
                            "Verify the ratio against the official corporate circular before approving."
                        )
                title_parts = []
                for op in remaining_ops:
                    ak = str(op.get("action_kind") or "")
                    if ak == "SPLIT":
                        title_parts.append(f"Split {op['ratio_num']}:{op['ratio_den']}")
                    elif ak == "BONUS":
                        title_parts.append(f"Bonus {op['ratio_num']}:{op['ratio_den']}")
                    elif ak == "ISIN_CHANGE":
                        title_parts.append("ISIN change")
                title = f"{inst_name}: {' + '.join(title_parts)} ({ex_iso})"
                _record_proposal(
                    enqueue_change_set(
                        conn,
                        operations=remaining_ops,
                        producer=PRODUCER,
                        producer_label=PRODUCER_LABEL,
                        evidence=nse_exec_evidence,
                        retry_key=_retry_key(
                            f"builtin:ca:nse:{canon_isin}:{ex_iso}",
                            {
                                "ops": remaining_ops,
                                "evidence": nse_exec_evidence,
                                "warnings": warnings,
                            },
                        ),
                        title=title,
                        proposal_meta={
                            "inferred_from_prices": False,
                            "warnings": warnings,
                            "target_instrument_id": canon_id,
                        },
                    )
                )
                _replace_proposals_without_isin_change(conn, remaining_ops, instrument_id=canon_id)

        # Enqueue standalone "Needs details" notices for NSE demerger/merger/rights/unparseable.
        for nkind, r in nse_notice_rows:
            purpose_text = str(r["raw_purpose"])
            only_record_date = _only_record_date(r)
            if not only_record_date and r["record_date"]:
                _drop_replaced_notices(
                    conn,
                    r,
                    isin=canon_isin,
                    instrument_id=canon_id,
                    dates={str(r["record_date"])} - {ex_iso},
                )
            if only_record_date:
                announced = f"(record date {ex_iso}) without an ex-date"
                enter = "the ex-date and the exact terms"
            else:
                announced = f"(ex-date {ex_iso})"
                enter = "the exact terms"
            guidance = (
                f"NSE announced '{purpose_text}' {announced}. "
                f"Open this holding to enter {enter} from the official circular, "
                "or ask an AI agent connected via MCP to propose the full details."
            )
            notice_op: dict[str, Any] = {
                "op": "corporate_action_notice",
                "notice_kind": nkind,
                "isin": canon_isin,
                "instrument_id": canon_id,
                "ex_date": ex_iso,
                "purpose_text": purpose_text,
                "guidance": guidance,
            }
            if r["record_date"]:
                notice_op["record_date"] = str(r["record_date"])
            if nkind != "UNPARSEABLE" and conn.execute(
                "SELECT 1 FROM review_items WHERE dedup_key = ?",
                (change_set_dedup_key(conn, [{**notice_op, "notice_kind": "UNPARSEABLE"}]),),
            ).fetchone():
                # The same announcement is in the Inbox from before Chavanni knew its kind.
                continue
            notice_ev = [_row_evidence(r)]
            _record_notice(
                enqueue_change_set(
                    conn,
                    operations=[notice_op],
                    producer=PRODUCER,
                    producer_label=PRODUCER_LABEL,
                    evidence=notice_ev,
                    retry_key=_retry_key(
                        f"builtin:ca:notice:{canon_isin}:{ex_iso}:{nkind}",
                        {"op": notice_op, "evidence": notice_ev},
                    ),
                    title=(
                        f"{inst_name}: {_notice_name(nkind, r)} needs details "
                        f"({'record date ' if only_record_date else ''}{ex_iso})"
                    ),
                    proposal_meta={
                        "inferred_from_prices": False,
                        "warnings": [],
                        "target_instrument_id": canon_id,
                    },
                    allow_internal_ops=True,
                )
            )

        # 2. Process BSE-only observations NOT already covered by official NSE evidence on this date.
        if not bse_rows:
            continue

        bse_isin_rows = [r for r in bse_rows if str(r["event_category"]) == "isin_change" and r["new_isin"]]
        bse_ratio_rows = [r for r in bse_rows if str(r["event_category"]) == "price_ratio"]

        if bse_isin_rows and not nse_covered_isin_change:
            r = bse_isin_rows[0]
            new_isin = clean_isin(str(r["new_isin"]))
            if valid_isin_format(new_isin) and new_isin != canon_isin:
                prv = Decimal(str(r["prev_close"])) if r["prev_close"] else None
                cls = Decimal(str(r["close_price"])) if r["close_price"] else None
                ratio = match_price_ratio(prv, cls, corroborated_new_isin=True)
                ev = [_row_evidence(r)]
                if ratio is not None:
                    ops: list[dict[str, Any]] = [
                        {
                            "op": "corporate_action",
                            "action_kind": "SPLIT",
                            "isin": canon_isin,
                            "ex_date": ex_iso,
                            "ratio_num": str(ratio.num),
                            "ratio_den": str(ratio.den),
                        },
                        {
                            "op": "corporate_action",
                            "action_kind": "ISIN_CHANGE",
                            "isin": canon_isin,
                            "ex_date": ex_iso,
                            "new_isin": new_isin,
                        },
                    ]
                    remaining = [op for op in ops if not all_ops_already_recorded(conn, [op])]
                    if remaining:
                        bse_title_parts: list[str] = []
                        for rop in remaining:
                            ak = str(rop.get("action_kind") or "")
                            if ak == "SPLIT":
                                bse_title_parts.append(f"Split {ratio.label}")
                            elif ak == "ISIN_CHANGE":
                                bse_title_parts.append("ISIN change")
                        bse_title_summary = " + ".join(bse_title_parts) or f"Split {ratio.label} + ISIN change"
                        _record_proposal(
                            enqueue_change_set(
                                conn,
                                operations=remaining,
                                producer=PRODUCER,
                                producer_label=PRODUCER_LABEL,
                                evidence=ev,
                                retry_key=_retry_key(
                                    f"builtin:ca:bse:{canon_isin}:{ex_iso}:split_isin",
                                    {"ops": remaining, "evidence": ev},
                                ),
                                title=f"{inst_name}: {bse_title_summary} ({ex_iso})",
                                proposal_meta={
                                    "inferred_from_prices": True,
                                    "warnings": [],
                                    "target_instrument_id": canon_id,
                                },
                            )
                        )
                else:
                    # Check if there was a large ambiguous price move (outside 0.80x..1.25x):
                    # if ambiguous, surface as Needs details without guessing a ratio.
                    ambiguous_price_jump = False
                    if prv is not None and cls is not None and cls > ZERO:
                        obs = prv / cls
                        if obs > Decimal("1.25") or obs < Decimal("0.80"):
                            ambiguous_price_jump = True
                    if ambiguous_price_jump:
                        notice_op = {
                            "op": "corporate_action_notice",
                            "notice_kind": "UNPARSEABLE",
                            "isin": canon_isin,
                            "instrument_id": canon_id,
                            "ex_date": ex_iso,
                            "purpose_text": (
                                f"BSE scrip {r['scrip_code']} changed ISIN to {new_isin} with "
                                f"overnight price ₹{prv} -> ₹{cls} (ambiguous ratio)."
                            ),
                            "guidance": (
                                "A BSE-only ISIN change occurred alongside an ambiguous overnight "
                                "price jump. Open this holding to enter the exact split/consolidation "
                                "ratio and new ISIN from the official circular."
                            ),
                        }
                        _record_notice(
                            enqueue_change_set(
                                conn,
                                operations=[notice_op],
                                producer=PRODUCER,
                                producer_label=PRODUCER_LABEL,
                                evidence=ev,
                                retry_key=_retry_key(
                                    f"builtin:ca:bse:notice:{canon_isin}:{ex_iso}",
                                    {"op": notice_op, "evidence": ev},
                                ),
                                title=f"{inst_name}: ISIN change needs details ({ex_iso})",
                                proposal_meta={
                                    "inferred_from_prices": True,
                                    "warnings": [],
                                    "target_instrument_id": canon_id,
                                },
                                allow_internal_ops=True,
                            )
                        )
                    else:
                        ops = [
                            {
                                "op": "corporate_action",
                                "action_kind": "ISIN_CHANGE",
                                "isin": canon_isin,
                                "ex_date": ex_iso,
                                "new_isin": new_isin,
                            }
                        ]
                        _record_proposal(
                            enqueue_change_set(
                                conn,
                                operations=ops,
                                producer=PRODUCER,
                                producer_label=PRODUCER_LABEL,
                                evidence=ev,
                                retry_key=_retry_key(
                                    f"builtin:ca:bse:{canon_isin}:{ex_iso}:isin",
                                    {"ops": ops, "evidence": ev},
                                ),
                                title=f"{inst_name}: ISIN change -> {new_isin} ({ex_iso})",
                                proposal_meta={
                                    "inferred_from_prices": True,
                                    "warnings": [],
                                    "target_instrument_id": canon_id,
                                },
                            )
                        )
        elif bse_ratio_rows and not nse_covered_split_or_bonus:
            r = bse_ratio_rows[0]
            prv = Decimal(str(r["prev_close"])) if r["prev_close"] else None
            cls = Decimal(str(r["close_price"])) if r["close_price"] else None
            ratio = match_price_ratio(prv, cls, corroborated_new_isin=False)
            if ratio is None:
                continue
            ev = [_row_evidence(r)]
            split_op: dict[str, Any] = {
                "op": "corporate_action",
                "action_kind": "SPLIT",
                "isin": canon_isin,
                "ex_date": ex_iso,
                "ratio_num": str(ratio.num),
                "ratio_den": str(ratio.den),
            }
            if ratio.is_forward and ratio.bonus_ratio is not None:
                b_num, b_den = ratio.bonus_ratio
                bonus_op: dict[str, Any] = {
                    "op": "corporate_action",
                    "action_kind": "BONUS",
                    "isin": canon_isin,
                    "ex_date": ex_iso,
                    "ratio_num": str(b_num),
                    "ratio_den": str(b_den),
                }
                choices = [
                    {
                        "id": "split",
                        "label": f"Split ({ratio.num}:{ratio.den}) — Inferred from prices",
                        "operations": [split_op],
                        "evidence": ev,
                    },
                    {
                        "id": "bonus",
                        "label": f"Bonus ({b_num} for {b_den}) — Inferred from prices",
                        "operations": [bonus_op],
                        "evidence": ev,
                    },
                ]
                _record_proposal(
                    enqueue_change_set(
                        conn,
                        operations=[split_op],
                        choices=choices,
                        producer=PRODUCER,
                        producer_label=PRODUCER_LABEL,
                        evidence=ev,
                        retry_key=_retry_key(
                            f"builtin:ca:bse:{canon_isin}:{ex_iso}:choice",
                            {"choices": choices, "evidence": ev},
                        ),
                        title=f"{inst_name}: Split {ratio.label} or Bonus {b_num}:{b_den} ({ex_iso})",
                        proposal_meta={
                            "inferred_from_prices": True,
                            "warnings": [],
                            "target_instrument_id": canon_id,
                        },
                    )
                )
            else:
                _record_proposal(
                    enqueue_change_set(
                        conn,
                        operations=[split_op],
                        producer=PRODUCER,
                        producer_label=PRODUCER_LABEL,
                        evidence=ev,
                        retry_key=_retry_key(
                            f"builtin:ca:bse:{canon_isin}:{ex_iso}:consolidation",
                            {"split": split_op, "evidence": ev},
                        ),
                        title=f"{inst_name}: Consolidation {ratio.label} ({ex_iso})",
                        proposal_meta={
                            "inferred_from_prices": True,
                            "warnings": [],
                            "target_instrument_id": canon_id,
                        },
                    )
                )

    return {
        "skipped": False,
        "as_of": effective_as_of.isoformat(),
        "feed_rows_scanned": len(feed_rows),
        "proposals_submitted": proposals_submitted,
        "notices_submitted": notices_submitted,
        "proposals_created": proposals_created,
        "notices_created": notices_created,
        "proposals_deduplicated": proposals_deduplicated,
        "notices_deduplicated": notices_deduplicated,
    }
