"""Shared constants, lookup helpers and data structures for the ingestion pipeline."""

from __future__ import annotations

import dataclasses
import json
import sqlite3
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from chavanni.core.account_labels import account_label
from chavanni.core.ingest.accounts import (
    PAN_RE,
    amc_first_token,
    is_unnamed_fund_house,
)
from chavanni.core.ingest.depository import (
    DEPOSITORY_EVENT_TYPES,
    CapturedState,
    StoredSettlement,
)
from chavanni.core.ingest.models import (
    GroupSnapshot,
    ImportResult,
    ParsedAccount,
    ParsedEvent,
    ParsedInstrument,
)
from chavanni.core.ledger.isin_history import instrument_group_ids, stored_instrument_row_by_isin
from chavanni.core.ledger.quality import (
    folio_covers,
)
from chavanni.core.ledger.settlement import (
    DEPOSITORY_TXN_KEY,
)
from chavanni.core.secrets import mask_pan

MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB
VALID_CONFLICT_RESOLUTIONS = frozenset({"skip", "keep_both", "replace_existing"})
# Answers to a `question` row (an unmatched depository credit or debit, issue #14).
VALID_QUESTION_ANSWERS = frozenset({"add", "skip"})
ACQUISITION_TYPES = frozenset(
    {
        "OPENING_LOT",
        "BUY",
        "DIVIDEND_REINVEST",
        "SWITCH_IN",
        "SWITCH_IN_MERGER",
        "SEGREGATION",
        "SGB_ISSUE",
        "TRANSFER_IN",
        "RSU_VEST",
    }
)
DISPOSAL_TYPES = frozenset(
    {"SELL", "SWITCH_OUT", "SWITCH_OUT_MERGER", "REDEMPTION", "TRANSFER_OUT"}
)
ZERO_DEC = Decimal("0")


CHAVANNI_CSV_SOURCE = "chavanni_csv"
MAPPED_SOURCE = "column_mapping"


def number_repeated_rows(
    events: Sequence[ParsedEvent], account_of: Mapping[str, object]
) -> list[ParsedEvent]:
    """Count equal rows of one CSV per account they are filed under, in file order.

    The parser counts them per account block. Two blocks (with and without a PAN, or one whose PAN
    the person corrected) can end up in one account, where equal rows are still separate trades.
    """
    seen: Counter[tuple[object, str]] = Counter()
    numbered: list[ParsedEvent] = []
    for ev in events:
        key = (account_of.get(ev.account_key, ev.account_key), ev.dedup_key)
        numbered.append(dataclasses.replace(ev, occurrence_index=seen[key]))
        seen[key] += 1
    return numbered


def pan_confirmation_required(u: object) -> bool:
    """Whether a preview account still needs a PAN confirmation from the user."""
    external_id = str(getattr(u, "external_id", ""))
    detected_pan = getattr(u, "detected_pan", None)
    existing_pan = getattr(u, "existing_pan", None)
    if getattr(u, "is_secondary_joint_copy", False):
        return False
    if getattr(u, "linked_account_without_pan", False) or getattr(u, "owner_conflict", None):
        return True
    if external_id == "ZERODHA-PRIMARY" and detected_pan is None:
        return True
    if not getattr(u, "needs_confirmation", False):
        return False
    return not detected_pan and not existing_pan


def _unconfirmed_label(u: object) -> str:
    return account_label(
        getattr(u, "institution", ""), getattr(u, "external_id", ""), getattr(u, "kind", None)
    )


def pan_required_message(u: object) -> str:
    if conflict := getattr(u, "owner_conflict", None):
        return str(conflict)
    return f"Choose a PAN for {_unconfirmed_label(u)}."


def invalid_pan_message(u: object) -> str:
    return f"Enter a valid PAN for {_unconfirmed_label(u)} (for example ABCDE1234F)."


def group_question_prompt(g: object) -> str:
    """The same plain sentence in the API refusal, CLI and Inbox for an unanswered group."""
    name = str(getattr(g, "instrument_name", ""))
    pan = getattr(g, "pan", None)
    label = f"{name} ({mask_pan(str(pan))})" if pan else name
    reason = str(getattr(g, "reason", ""))
    return f"Answer: choose Add or Skip for the unmatched depository rows of {label}: {reason}"


def commit_blockers(
    preview: object,
    *,
    pan_confirmations: Mapping[str, str] | None = None,
    account_overrides: Mapping[str, int] | None = None,
    depository_answers: Mapping[str, str] | None = None,
    conflict_resolutions: Mapping[int, str] | None = None,
) -> list[str]:
    """Everything still missing before a preview can be committed, in one list.

    Conflicts are settled by their preselected skip, so they never block a commit.
    """
    missing: list[str] = []
    overrides = account_overrides or {}
    confirmations = {
        str(k): str(v).strip().upper()
        for k, v in (pan_confirmations or {}).items()
        if str(v).strip()
    }
    for u in getattr(preview, "unconfirmed_accounts", []):
        if getattr(u, "is_secondary_joint_copy", False):
            continue
        provided = confirmations.get(u.account_key)
        if provided:
            if not PAN_RE.match(provided):
                missing.append(invalid_pan_message(u))
            continue
        in_override = u.account_key in overrides
        if in_override and not getattr(u, "linked_account_without_pan", False):
            continue
        if pan_confirmation_required(u):
            missing.append(pan_required_message(u))
    answers = {
        str(k): str(v).strip().lower()
        for k, v in (depository_answers or {}).items()
        if str(v).strip()
    }
    for g in getattr(preview, "depository_groups", []):
        if g.question_kind is None:
            continue
        if answers.get(g.group_key) not in VALID_QUESTION_ANSWERS:
            missing.append(group_question_prompt(g))
    _ = conflict_resolutions
    return missing

def instrument_has_live_rows(conn: sqlite3.Connection, instrument_id: int) -> bool:
    """Whether an instrument still has an active ledger event or committed statement row."""
    if conn.execute(
        """
        SELECT 1 FROM ledger_events le
        WHERE le.instrument_id = ?
          AND le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        LIMIT 1
        """,
        (int(instrument_id),),
    ).fetchone():
        return True
    if conn.execute(
        """
        SELECT 1 FROM statement_snapshots s
        JOIN import_files f ON f.id = s.import_file_id
        WHERE s.instrument_id = ? AND f.status = 'committed'
        LIMIT 1
        """,
        (int(instrument_id),),
    ).fetchone():
        return True
    return False


def _find_existing_instrument(conn: sqlite3.Connection, inst: ParsedInstrument) -> sqlite3.Row | None:
    if inst.kind == "nps":
        from chavanni.core.nps import nps_details_from_metadata

        wanted = nps_details_from_metadata(
            inst.metadata,
            ticker=inst.ticker,
            amc=inst.amc,
        )
        if wanted is not None:
            for cand in conn.execute("SELECT * FROM instruments WHERE kind = 'nps' ORDER BY id"):
                try:
                    meta = json.loads(cand["metadata"] or "{}")
                except (TypeError, ValueError):
                    meta = {}
                existing = nps_details_from_metadata(
                    meta if isinstance(meta, dict) else {},
                    ticker=cand["ticker"],
                    amc=cand["amc"],
                )
                if existing is not None and existing.tier == wanted.tier and existing.scheme_code == wanted.scheme_code:
                    return cand
        return None
    # Storage follows the ISIN the file names: an import with an old ISIN stays on the old
    # instrument even while an ISIN link makes both read as one share (issue #26).
    if inst.isin:
        row = stored_instrument_row_by_isin(conn, inst.isin)
        if row:
            return row
    if inst.amfi_code:
        row = conn.execute("SELECT * FROM instruments WHERE amfi_code = ?", (inst.amfi_code,)).fetchone()
        if row:
            return row
    if inst.ticker:
        row = conn.execute(
            "SELECT * FROM instruments WHERE ticker = ? AND kind = ? ORDER BY id LIMIT 1",
            (inst.ticker, inst.kind),
        ).fetchone()
        if row:
            return row
    if not inst.isin and not inst.amfi_code and not inst.ticker:
        # EPF/PPF/custom entries have no ISIN, AMFI code or ticker; the same fund is identified by
        # kind and name so two CSV files for one EPF account land in one instrument/account.
        row = conn.execute(
            "SELECT * FROM instruments WHERE kind = ? AND lower(name) = lower(?) "
            "AND isin IS NULL AND amfi_code IS NULL AND ticker IS NULL",
            (inst.kind, inst.name.strip()),
        ).fetchone()
        if row:
            return row
    return None


def _has_active_history(
    conn: sqlite3.Connection,
    account_id: int,
    instrument_id: int,
    *,
    exclude_openings_of: int | None = None,
) -> bool:
    row = conn.execute(
        """
        SELECT 1 FROM ledger_events le
        WHERE le.account_id = ? AND le.instrument_id = ?
          AND le.event_type != 'REVERSAL'
          AND (? IS NULL OR le.event_type != 'OPENING_LOT' OR le.import_file_id IS NOT ?)
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        LIMIT 1
        """,
        (account_id, instrument_id, exclude_openings_of, exclude_openings_of),
    ).fetchone()
    return row is not None


def _active_events_for_dedup(
    conn: sqlite3.Connection,
    source_kind: str,
    account_id: int,
    dedup_key: str,
) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT le.id, le.import_file_id, le.trade_date, le.quantity, le.amount, le.price
        FROM ledger_events le
        WHERE le.source_kind = ? AND le.account_id = ? AND le.dedup_key = ?
          AND le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        ORDER BY le.occurrence_index ASC, le.id ASC
        """,
        (source_kind, account_id, dedup_key),
    ).fetchall()


def _active_events_for_dedup_all_sources(
    conn: sqlite3.Connection,
    account_id: int,
    dedup_key: str,
) -> list[sqlite3.Row]:
    """Active rows with this dedup key in the account, from every source kind (issue #40)."""
    return conn.execute(
        """
        SELECT le.id, le.import_file_id, le.source_kind, le.occurrence_index,
               le.trade_date, le.quantity, le.amount, le.price,
               COALESCE(f.filename, le.source_kind) AS filename
        FROM ledger_events le
        LEFT JOIN import_files f ON f.id = le.import_file_id
        WHERE le.account_id = ? AND le.dedup_key = ?
          AND le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        ORDER BY le.occurrence_index ASC, le.id ASC
        """,
        (account_id, dedup_key),
    ).fetchall()


def _same_dedup_conflict_from_other_source(
    source_kind: str,
    ev: ParsedEvent,
    active_matches: list[sqlite3.Row],
) -> sqlite3.Row | None:
    """The active row from another source kind that fills this row's occurrence slot.

    Same-source rows are the ordinary duplicate lookup. A matching dedup key from another kind of
    file is a conflict with the ordinary skip/keep/replace choices, not a silent skip and not a
    second purchase. Occurrence numbers keep two identical trades two: two equal rows in the new
    file against one in the ledger give one conflict and one new row.
    """
    same_source = [r for r in active_matches if r["source_kind"] == source_kind]
    others = [r for r in active_matches if r["source_kind"] != source_kind]
    if not others:
        return None
    slot = int(ev.occurrence_index) - len(same_source)
    if 0 <= slot < len(others):
        return others[slot]
    return None


def _user_suppressed_events_for_dedup(
    conn: sqlite3.Connection,
    source_kind: str,
    account_id: int,
    dedup_key: str,
) -> list[sqlite3.Row]:
    """Original events edited or deleted during their import's current commit.

    Not those an undo released (`ledger_released` of the file's summary): the file's rows without
    them are what a fresh import of the remaining files would have made.
    """
    return conn.execute(
        """
        SELECT le.id, le.import_file_id FROM ledger_events le
        JOIN import_files f ON f.id = le.import_file_id
        WHERE le.source_kind = ? AND le.account_id = ? AND le.dedup_key = ?
          AND le.event_type != 'REVERSAL' AND f.status = 'committed'
          AND le.id > json_extract(f.summary, '$.ledger_id_floor')
          AND NOT EXISTS (
              SELECT 1 FROM json_each(f.summary, '$.ledger_released') j WHERE j.value = le.id
          )
          AND EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL'
                AND rev.related_event_id = le.id
                AND (
                    json_extract(rev.detail, '$.user_deleted') = 1
                    OR json_extract(rev.detail, '$.user_edited') = 1
                    OR json_extract(rev.detail, '$.isin_link_id') IS NOT NULL
                )
          )
        ORDER BY le.occurrence_index ASC, le.id ASC
        """,
        (source_kind, account_id, dedup_key),
    ).fetchall()


def _user_suppressed_count_for_dedup(
    conn: sqlite3.Connection, source_kind: str, account_id: int, dedup_key: str
) -> int:
    return len(_user_suppressed_events_for_dedup(conn, source_kind, account_id, dedup_key))

def _same_day_conflicts(
    conn: sqlite3.Connection,
    account_id: int,
    instrument_id: int,
    ev: ParsedEvent,
    *,
    group_ids: Sequence[int] | None = None,
) -> list[sqlite3.Row]:
    """Active same-day rows of the same type in the account under another dedup key."""
    incoming_trade_id = str(ev.detail.get("trade_id") or "").strip()
    group = tuple(group_ids) if group_ids is not None else instrument_group_ids(conn, int(instrument_id))
    marks = ",".join("?" for _ in group)
    found = []
    for srow in conn.execute(
        f"""
        SELECT le.id, le.account_id, le.dedup_key, le.quantity, le.amount, le.detail
        FROM ledger_events le
        WHERE le.account_id = ? AND le.instrument_id IN ({marks})
          AND le.trade_date = ? AND le.event_type = ?
          AND le.dedup_key != ?
          AND le.event_type != 'REVERSAL'
          AND COALESCE(json_extract(le.detail, '$.cdsl_depository_txn'), 0) = 0
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        ORDER BY le.id
        """,
        (account_id, *group, ev.trade_date.isoformat(), ev.event_type, ev.dedup_key),
    ):
        try:
            sdetail = json.loads(srow["detail"] or "{}")
        except json.JSONDecodeError:
            sdetail = {}
        existing_trade_id = str(sdetail.get("trade_id") or "").strip()
        if incoming_trade_id and existing_trade_id and incoming_trade_id != existing_trade_id:
            continue
        found.append(srow)
    return found


def _cross_source_conflicts(
    conn: sqlite3.Connection,
    pan: str,
    instrument_id: int,
    account_id: int | None,
    ev: ParsedEvent,
    *,
    group_ids: Sequence[int] | None = None,
) -> list[sqlite3.Row]:
    """Active rows of the PAN's other accounts within two days with the same units and amount.

    Nearest day first: which of two candidates comes first must not depend on which of them an
    earlier undo appended later.
    """
    target_types = ACQUISITION_TYPES if ev.event_type in ACQUISITION_TYPES else DISPOSAL_TYPES
    if ev.event_type not in ACQUISITION_TYPES and ev.event_type not in DISPOSAL_TYPES:
        return []
    ev_detail = getattr(ev, "detail", None) or {}
    if isinstance(ev_detail, Mapping) and _is_opening_only(ev_detail):
        # A statement balance is a fact for its date; replay works out what it adds. It is never
        # a possible copy of a purchase (fix122d point 4).
        return []
    placeholders = ",".join("?" for _ in target_types)
    group = tuple(group_ids) if group_ids is not None else instrument_group_ids(conn, int(instrument_id))
    group_marks = ",".join("?" for _ in group)
    try:
        low_date = (ev.trade_date - timedelta(days=2)).isoformat()
    except OverflowError:
        low_date = date.min.isoformat()
    try:
        high_date = (ev.trade_date + timedelta(days=2)).isoformat()
    except OverflowError:
        high_date = date.max.isoformat()
    params: list[object] = [
        pan,
        *group,
        low_date,
        high_date,
        *sorted(target_types),
    ]
    if account_id is not None:
        params.append(account_id)
    params.append(ev.trade_date.isoformat())
    found = []
    for crow in conn.execute(
        f"""
        SELECT le.id, le.account_id, le.dedup_key, le.trade_date, le.event_type, le.quantity,
               le.amount, le.detail, a.institution, a.external_id,
               json_extract(le.detail, '$.cdsl_depository_txn') AS depository_txn
        FROM ledger_events le
        JOIN accounts a ON a.id = le.account_id
        WHERE a.owner_pan = ? AND a.status = 'active'
          AND le.instrument_id IN ({group_marks})
          AND le.trade_date BETWEEN ? AND ?
          AND le.event_type IN ({placeholders})
          {"AND le.account_id != ?" if account_id is not None else ""}
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        ORDER BY ABS(julianday(le.trade_date) - julianday(?)), le.id
        """,
        tuple(params),
    ):
        if crow["depository_txn"]:
            continue  # settled by the depository rule, not a row-by-row conflict
        if _is_opening_only(_detail_dict(crow["detail"])):
            continue  # statement balances are never copies of purchases
        if abs(Decimal(crow["quantity"])) != abs(ev.quantity):
            continue
        camt = abs(Decimal(crow["amount"]))
        if abs(camt - abs(ev.amount)) <= Decimal("1.00") or camt == 0 or ev.amount == 0:
            found.append(crow)
    return found


def _covering_folio_duplicates(
    conn: sqlite3.Connection,
    pan: str,
    instrument_id: int,
    incoming: ParsedAccount,
    ev: ParsedEvent,
    existing_account_id: int | None = None,
    *,
    group_ids: Sequence[int] | None = None,
) -> list[sqlite3.Row]:
    """Active rows of covering folios that are the same transaction as `ev`.

    A folio number without a suffix and its suffixed folios are separate accounts at import; a
    transaction that appears once under the short number and once under its full number is the
    same transaction (fix122d point 3).
    """
    if incoming.kind != "mf_folio" or _is_opening_only(ev.detail):
        return []
    incoming_generic = is_unnamed_fund_house(incoming.institution)
    incoming_amc = amc_first_token(incoming.institution)
    found: list[sqlite3.Row] = []
    group = tuple(group_ids) if group_ids is not None else instrument_group_ids(conn, int(instrument_id))
    group_marks = ",".join("?" for _ in group)
    for crow in conn.execute(
        f"""
        SELECT le.id, le.account_id, le.quantity, le.amount, le.detail,
               a.institution, a.external_id
        FROM ledger_events le
        JOIN accounts a ON a.id = le.account_id
        WHERE a.owner_pan = ? AND a.status = 'active' AND a.kind = 'mf_folio'
          AND le.instrument_id IN ({group_marks}) AND le.trade_date = ? AND le.event_type = ?
          AND le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        ORDER BY le.id
        """,
        (pan, *group, ev.trade_date.isoformat(), ev.event_type),
    ):
        if existing_account_id is not None and int(crow["account_id"]) == existing_account_id:
            continue
        if _is_opening_only(_detail_dict(crow["detail"])):
            continue
        cand_generic = is_unnamed_fund_house(crow["institution"])
        cand_amc = amc_first_token(str(crow["institution"] or ""))
        if not (incoming_generic or cand_generic or (incoming_amc and incoming_amc == cand_amc)):
            continue
        cand_ext = str(crow["external_id"] or "")
        if not (
            folio_covers(incoming.external_id, cand_ext)
            or folio_covers(cand_ext, incoming.external_id)
        ):
            continue
        if abs(abs(Decimal(crow["quantity"])) - abs(ev.quantity)) > Decimal("0.0000001"):
            continue
        if abs(abs(Decimal(crow["amount"])) - abs(ev.amount)) > Decimal("0.01"):
            continue
        found.append(crow)
    return found


@dataclasses.dataclass(slots=True)
class _GroupRunInfo:
    group_key: str
    pan: str
    instrument_id: int
    instrument_key: str
    instrument_name: str
    isin: str | None
    row_indices: tuple[int, ...]
    kept_row_indices: tuple[int, ...]
    has_broker_trades: bool


@dataclasses.dataclass(slots=True)
class _RunOutcome:
    result: ImportResult
    groups: dict[str, _GroupRunInfo]
    snapshots: dict[str, GroupSnapshot]
    captured: CapturedState | None
    inserted_event_ids: dict[int, int]
    stored_settlements: list[StoredSettlement]
    had_broker_by_group: dict[str, bool] = dataclasses.field(default_factory=dict)


def _is_depository_event(ev: ParsedEvent) -> bool:
    return (
        ev.event_type in DEPOSITORY_EVENT_TYPES
        and bool(ev.detail.get(DEPOSITORY_TXN_KEY))
    )

def _is_opening_only(detail: Mapping[str, object]) -> bool:
    return bool(detail.get("opening_balance_only") or detail.get("demat_opening_balance"))

def _chunks(ids: list[int], size: int = 500) -> Iterator[list[int]]:
    for i in range(0, len(ids), size):
        yield ids[i : i + size]


def _copy_rows(
    src: sqlite3.Connection, dst: sqlite3.Connection, select: str, table: str, params=()
) -> None:
    cur = src.execute(select, params)
    cols = [c[0] for c in cur.description]
    dst.executemany(
        f"INSERT OR REPLACE INTO {table} ({','.join(cols)}) VALUES ({','.join('?' * len(cols))})",
        (tuple(r) for r in cur),
    )

def _detail_dict(text: object) -> dict[str, Any]:
    try:
        detail = json.loads(str(text or "{}"))
    except json.JSONDecodeError:
        return {}
    return detail if isinstance(detail, dict) else {}

