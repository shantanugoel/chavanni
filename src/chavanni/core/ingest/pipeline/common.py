"""Shared constants, lookup helpers and data structures for the ingestion pipeline."""

from __future__ import annotations

import dataclasses
import heapq
import json
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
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
    IngestionError,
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
    KIND_UNCLEAR,
    KIND_UNKNOWN,
    classify_narration,
)
from chavanni.core.number_format import format_units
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
STATEMENT_V1_SOURCE = "statement_v1"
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
    if getattr(u, "owner_choice_required", False):
        return True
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
    if getattr(u, "owner_choice_required", False):
        return f"Choose whose file this is: {_unconfirmed_label(u)}."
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


def _instrument_live_record_kinds(conn: sqlite3.Connection, instrument_id: int) -> list[str]:
    """Return active record categories keeping an instrument (or its ISIN-link group) live."""
    from chavanni.core.ledger.isin_history import instrument_group_ids

    group = sorted(instrument_group_ids(conn, instrument_id))
    placeholders = ",".join("?" for _ in group)
    kinds: list[str] = []
    live_ev = conn.execute(
        f"""
        SELECT 1 FROM ledger_events le
        WHERE le.instrument_id IN ({placeholders}) AND le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events r
              WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id
          )
        LIMIT 1
        """,
        tuple(group),
    ).fetchone()
    if live_ev is not None:
        kinds.append("transactions")
    snap = conn.execute(
        f"SELECT 1 FROM statement_snapshots WHERE instrument_id IN ({placeholders}) LIMIT 1",
        tuple(group),
    ).fetchone()
    if snap is not None:
        kinds.append("statement balances")
    action = conn.execute(
        f"""
        SELECT 1 FROM corporate_actions
        WHERE retired_at IS NULL
          AND (instrument_id IN ({placeholders}) OR new_instrument_id IN ({placeholders}))
        LIMIT 1
        """,
        tuple(group) + tuple(group),
    ).fetchone()
    if action is not None:
        kinds.append("corporate actions")
    return kinds


def instrument_has_live_rows(conn: sqlite3.Connection, instrument_id: int) -> bool:
    """True when an instrument (or its ISIN-link group) has active events, snapshots, or actions."""
    return bool(_instrument_live_record_kinds(conn, instrument_id))


def check_or_release_isin_currency_conflict(
    conn: sqlite3.Connection,
    isin: str,
    wanted_currency: str,
    *,
    release: bool = False,
) -> bool:
    """Handle an existing instrument carrying `isin` in another currency.

    - If it (or its ISIN-link group) still has active events, snapshots, or unretired corporate
      actions, refuse with a plain message naming what remains.
    - If every prior row was undone/deleted, optionally clear its ISIN (when `release=True`) and
      record `released_isin` in metadata so undo replay of dead imports still recognises the row
      without altering trigger 012.
    Returns True if a dead other-currency row was found (and released when `release=True`).
    """
    clean_isin = str(isin or "").strip().upper()
    if not clean_isin:
        return False
    row = stored_instrument_row_by_isin(conn, clean_isin)
    if row is None:
        return False
    row_ccy = str(row["currency"] or "INR").strip().upper() or "INR"
    want_ccy = str(wanted_currency or "INR").strip().upper() or "INR"
    if row_ccy == want_ccy:
        return False
    live_kinds = _instrument_live_record_kinds(conn, int(row["id"]))
    if live_kinds:
        if len(live_kinds) == 1:
            what = live_kinds[0]
        else:
            what = ", ".join(live_kinds[:-1]) + f" and {live_kinds[-1]}"
        raise IngestionError(
            f"{row['name']} ({clean_isin}) is already recorded in {row_ccy} "
            f"(it still has active {what}). "
            f"Remove or undo those {row_ccy} records first, then add it in {want_ccy}."
        )
    if release:
        conn.execute(
            """
            UPDATE instruments
            SET isin = NULL,
                metadata = json_set(
                    CASE WHEN json_valid(coalesce(metadata, '')) THEN metadata ELSE '{}' END,
                    '$.released_isin',
                    ?
                )
            WHERE id = ?
            """,
            (clean_isin, int(row["id"])),
        )
    return True


def stored_instrument_matches_parsed(stored: sqlite3.Row | None, inst: ParsedInstrument) -> bool:
    """Whether a stored `instruments` row still represents `inst` for undo / re-read pinning (#327).

    Shared by undo replay and re-read pinning so both:
    - keep historical ticker-matched imports (including `-EQ`/`.NS`/`.BO` suffixes) pinned,
    - allow two fund ISINs sharing an AMFI code and legacy empty-ISIN rows matched by ticker/AMFI,
    - recognise dead rows whose ISIN was released to another currency (`metadata.released_isin`),
    - refuse / unpin when currency changed or an ISIN-bearing file was filed onto a different ISIN.
    """
    if stored is None:
        return False
    from chavanni.core.ledger.listing import _normalize_ticker

    keys = stored.keys()
    stored_ccy = (
        str(stored["currency"] or "INR").strip().upper()
        if "currency" in keys
        else "INR"
    ) or "INR"
    inst_ccy = str(inst.currency or "INR").strip().upper() or "INR"
    if stored_ccy != inst_ccy:
        return False
    stored_isin = str(stored["isin"] or "").strip().upper()
    stored_amfi = str(stored["amfi_code"] or "").strip()
    stored_ticker = _normalize_ticker(stored["ticker"])
    released_isin = ""
    if not stored_isin and "metadata" in keys and stored["metadata"]:
        try:
            meta = json.loads(str(stored["metadata"]))
        except (TypeError, ValueError):
            meta = {}
        if isinstance(meta, dict):
            released_isin = str(meta.get("released_isin") or "").strip().upper()
    if inst.isin:
        wanted_isin = inst.isin.strip().upper()
        if stored_isin:
            return stored_isin == wanted_isin or (
                bool(inst.amfi_code) and stored_amfi == inst.amfi_code.strip()
            )
        return (
            released_isin == wanted_isin
            or (bool(inst.amfi_code) and stored_amfi == inst.amfi_code.strip())
            or (bool(inst.ticker) and stored_ticker == _normalize_ticker(inst.ticker))
        )
    if inst.amfi_code:
        return stored_amfi == inst.amfi_code.strip()
    if inst.ticker:
        return stored_ticker == _normalize_ticker(inst.ticker)
    return True


def _find_existing_instrument(
    conn: sqlite3.Connection,
    inst: ParsedInstrument,
    fd_account_id: int | None = None,
    *,
    pinned_id: int | None = None,
) -> sqlite3.Row | None:
    def _same_ccy(row: sqlite3.Row | None) -> sqlite3.Row | None:
        if row is None:
            return None
        row_ccy = str(row["currency"] or "INR").strip().upper() or "INR"
        inst_ccy = str(inst.currency or "INR").strip().upper() or "INR"
        return row if row_ccy == inst_ccy else None

    if pinned_id is not None:
        row = conn.execute(
            "SELECT * FROM instruments WHERE id = ?",
            (int(pinned_id),),
        ).fetchone()
        if row is not None:
            return row
    if inst.kind == "fixed_deposit":
        from chavanni.core.ledger.fixed_deposits import (
            deposit_terms,
            ensure_deposit_tracking,
            find_deposit,
        )

        terms = deposit_terms(inst.metadata)
        summary = terms.get("tracking") == "summary"
        try:
            if inst.fd_instrument_id is not None:
                instrument = conn.execute(
                    "SELECT * FROM instruments WHERE id = ? AND kind = 'fixed_deposit'",
                    (inst.fd_instrument_id,),
                ).fetchone()
                if instrument is not None:
                    ensure_deposit_tracking(instrument, summary=summary)
                return instrument
            return find_deposit(
                conn, fd_account_id, inst.name, terms.get("reference", ""), summary=summary,
            )
        except ValueError as exc:
            raise IngestionError(str(exc)) from exc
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
    inst_ccy = str(inst.currency or "INR").strip().upper() or "INR"
    if inst.isin:
        row = stored_instrument_row_by_isin(conn, inst.isin)
        if row:
            if _same_ccy(row) is not None:
                return row
            # Different currency on the same ISIN: refuse if active rows exist; if all prior
            # rows were undone/deleted, leave unmatched so commit releases the dead ISIN.
            check_or_release_isin_currency_conflict(conn, inst.isin, inst_ccy, release=False)
            row = None
    if inst.amfi_code:
        row = conn.execute("SELECT * FROM instruments WHERE amfi_code = ?", (inst.amfi_code,)).fetchone()
        if row:
            return row
    if inst.ticker:
        if inst.kind in ("equity", "etf"):
            from chavanni.core.tax.fund_class import (
                indian_listed_answer,
                is_foreign_isin,
                is_indian_isin,
            )

            if inst.isin:
                # Reverse match (#327): an incoming Indian ISIN attaches to an existing ISIN-less
                # row ONLY when the user explicitly marked that row listed in India; an incoming
                # foreign ISIN attaches ONLY when marked NOT listed in India (or already non-INR).
                want_answer: bool | None = None
                if is_indian_isin(inst.isin):
                    want_answer = True
                elif is_foreign_isin(inst.isin):
                    want_answer = False
                if want_answer is not None:
                    row = conn.execute(
                        "SELECT * FROM instruments WHERE upper(trim(coalesce(ticker, ''))) = ? "
                        "AND kind = ? AND coalesce(trim(isin), '') = '' "
                        "AND upper(trim(coalesce(currency, 'INR'))) = ? ORDER BY id LIMIT 1",
                        (inst.ticker.strip().upper(), inst.kind, inst_ccy),
                    ).fetchone()
                    if row is not None:
                        if inst_ccy != "INR" and want_answer is False:
                            return row
                        try:
                            meta = json.loads(row["metadata"] or "{}")
                        except (TypeError, ValueError):
                            meta = {}
                        if indian_listed_answer(meta if isinstance(meta, dict) else {}) is want_answer:
                            return row
                return None
            # Incoming row has no ISIN: only auto-match an existing ISIN-less row; never silently
            # attach to an Indian-ISIN catalogue row (#327).
            row = conn.execute(
                "SELECT * FROM instruments WHERE upper(trim(coalesce(ticker, ''))) = ? "
                "AND kind = ? AND coalesce(trim(isin), '') = '' "
                "AND upper(trim(coalesce(currency, 'INR'))) = ? ORDER BY id LIMIT 1",
                (
                    inst.ticker.strip().upper(),
                    inst.kind,
                    inst_ccy,
                ),
            ).fetchone()
            if row:
                return row
            return None
        # A ticker stays when a split or merger changes the ISIN, so a share stored with another
        # ISIN isn't the file's: its units would be read as units of after the split.
        row = conn.execute(
            "SELECT * FROM instruments WHERE ticker = ? AND kind = ? "
            "AND (? = 0 OR coalesce(trim(isin), '') = '') "
            "AND upper(trim(coalesce(currency, 'INR'))) = ? ORDER BY id LIMIT 1",
            (
                inst.ticker,
                inst.kind,
                1 if inst.isin else 0,
                str(inst.currency or "INR").strip().upper() or "INR",
            ),
        ).fetchone()
        if row:
            return row
    if not inst.isin and not inst.amfi_code and not inst.ticker:
        # EPF/PPF/custom entries have no ISIN, AMFI code or ticker; the same fund is identified by
        # kind and name so two CSV files for one EPF account land in one instrument/account.
        row = conn.execute(
            "SELECT * FROM instruments WHERE kind = ? AND lower(name) = lower(?) "
            "AND isin IS NULL AND amfi_code IS NULL AND ticker IS NULL "
            "AND upper(trim(coalesce(currency, 'INR'))) = ?",
            (
                inst.kind,
                inst.name.strip(),
                str(inst.currency or "INR").strip().upper() or "INR",
            ),
        ).fetchone()
        if row:
            return row
    return None


def _stored_dedup_keys(conn: sqlite3.Connection, account_id: int) -> set[str]:
    """Every dedup key the account has a row for, active, reversed or cancelled by a statement.

    A key that is not here has no held, suppressed or conflicting row, so a large file does not
    need a query for each of its new rows.
    """
    return {
        str(row[0])
        for row in conn.execute(
            "SELECT DISTINCT dedup_key FROM ledger_events WHERE account_id = ?", (account_id,)
        )
    } | set(_cancelled_counts(conn, account_id))


# CAMS, KFintech and MFCentral print the same registrar records, and one parser reads them all: an
# equal row from any of them is the same transaction.
_FOLIO_CAS_SOURCES = ("cas_cams", "cas_kfintech", "cas_mfcentral")


def dedup_sources(source_kind: str) -> tuple[str, ...]:
    """The source kinds whose rows with one dedup key are the same row as this kind's."""
    return _FOLIO_CAS_SOURCES if source_kind in _FOLIO_CAS_SOURCES else (source_kind,)


def _cancelled_counts(
    conn: sqlite3.Connection, account_id: int, dedup_key: str | None = None
) -> dict[str, int]:
    """Dedup key -> how many rows with it an imported statement shows as reversed (issue #264).

    The most in one statement, not the sum: two statements that both cover the reversal list the
    same one. See `ParsedStatement.cancelled`.
    """
    out: dict[str, int] = {}
    for row in conn.execute(
        """
        SELECT j.key, j.value FROM import_files f,
               json_each(f.summary, '$.cancelled."' || :account || '"') j
        WHERE f.status = 'committed' AND f.source_kind IN (SELECT value FROM json_each(:kinds))
          AND (:key IS NULL OR j.key = :key)
        """,
        {
            "account": int(account_id),
            "kinds": json.dumps(_FOLIO_CAS_SOURCES),
            "key": dedup_key,
        },
    ):
        out[str(row[0])] = max(out.get(str(row[0]), 0), int(row[1]))
    return out


def rows_cancelled_by_statement(
    conn: sqlite3.Connection,
    source_kind: str,
    events: Iterable[ParsedEvent],
    cancelled: Iterable[ParsedEvent],
    account_ids: Mapping[str, int],
) -> list[sqlite3.Row]:
    """Saved rows that this statement shows as reversed, so a commit takes them out.

    The purchase came with a statement that ended before its reversal (or the reversal with one that
    began after the purchase). Of equal rows, as many stay as this statement keeps itself.
    """
    dropped: Counter[tuple[int, str]] = Counter()
    for ev in cancelled:
        if ev.account_key in account_ids:
            dropped[(account_ids[ev.account_key], ev.dedup_key)] += 1
    if not dropped:
        return []
    kept: Counter[tuple[int, str]] = Counter()
    for ev in events:
        if ev.account_key in account_ids:
            kept[(account_ids[ev.account_key], ev.dedup_key)] += 1
    out: list[sqlite3.Row] = []
    for (acc_id, key), count in dropped.items():
        held = _active_events_for_dedup(conn, source_kind, acc_id, key)
        extra = min(count, len(held) - kept[(acc_id, key)])
        if extra > 0:
            out.extend(held[-extra:])
    return out


def edited_rows_cancelled_by_statement(
    conn: sqlite3.Connection,
    source_kind: str,
    cancelled: Iterable[ParsedEvent],
    account_ids: Mapping[str, int],
) -> list[sqlite3.Row]:
    """Rows the user made by editing one that this statement shows as reversed. They stay."""
    keys = {(account_ids[e.account_key], e.dedup_key) for e in cancelled if e.account_key in account_ids}
    return [
        row
        for acc_id, key in sorted(keys)
        for original in _user_suppressed_events_for_dedup(conn, source_kind, acc_id, key)
        for row in conn.execute(
            """
            SELECT le.id, le.quantity, le.trade_date FROM ledger_events le
            WHERE le.source_kind = 'manual_edit' AND le.related_event_id = ?
              AND NOT EXISTS (
                  SELECT 1 FROM ledger_events rev
                  WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
              )
            """,
            (int(original["id"]),),
        )
    ]


def _rows_text(conn: sqlite3.Connection, rows: Sequence[sqlite3.Row]) -> str:
    """The first few of these saved rows in words: units, name, day and the file they came from."""
    said = []
    for row in rows[:5]:
        name, filename = conn.execute(
            "SELECT i.name, f.filename FROM ledger_events le "
            "JOIN instruments i ON i.id = le.instrument_id "
            "LEFT JOIN import_files f ON f.id = le.import_file_id WHERE le.id = ?",
            (int(row["id"]),),
        ).fetchone()
        said.append(
            f"{format_units(Decimal(row['quantity']))} units of {name} on {row['trade_date']}"
            + (f" (from {filename})" if filename else "")
        )
    if len(rows) > len(said):
        said.append(f"{len(rows) - len(said)} more")
    return "; ".join(said)


def cancelled_rows_text(conn: sqlite3.Connection, rows: Sequence[sqlite3.Row]) -> str:
    """Says which saved rows an import takes out because its statement shows them as reversed."""
    return (
        "This statement shows these saved transactions were reversed, as when a SIP payment "
        f"fails, so importing it takes them out: {_rows_text(conn, rows)}."
    )


def edited_cancelled_rows_text(conn: sqlite3.Connection, rows: Sequence[sqlite3.Row]) -> str:
    return (
        "This statement shows these transactions were reversed, but you edited them, so they stay: "
        f"{_rows_text(conn, rows)}. If they were reversed, delete them in Holdings → Ledger events."
    )


# A row (`le`, of the file `f`) that the user deleted or edited during its import's current commit.
# Not one that an undo released (`ledger_released` of the file's summary): the file's rows without
# it are what a fresh import of the remaining files would have made.
_REMOVED_BY_USER_SQL = """
    f.status = 'committed'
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
"""


def _depository_copies(
    conn: sqlite3.Connection,
    account_id: int,
    ev: ParsedEvent,
    group_ids: Sequence[int],
) -> list[tuple[sqlite3.Row, bool]]:
    """Saved CDSL rows that are this row in CDSL's other format; True if the user removed the row.

    DPC9 rows have no settlement number, and may have a price; UDiFF and CSV rows are the other way
    round. So the keys differ, but not the day, the direction and the units.
    """
    marks = ",".join("?" for _ in group_ids)
    active = (
        "NOT EXISTS (SELECT 1 FROM ledger_events rev "
        "WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id)"
    )
    out: list[tuple[sqlite3.Row, bool]] = []
    settlement = str(ev.detail.get("settlement_id") or "").strip()
    for row in conn.execute(
        f"""
        SELECT le.id, le.quantity, le.amount, le.detail, {active} AS active
        FROM ledger_events le
        LEFT JOIN import_files f ON f.id = le.import_file_id
        WHERE le.source_kind = 'cdsl_dpc9' AND le.account_id = ?
          AND le.instrument_id IN ({marks})
          AND le.trade_date = ? AND le.event_type = ? AND le.dedup_key != ?
          AND json_extract(le.detail, '$.cdsl_depository_txn') = 1
          AND ({active} OR ({_REMOVED_BY_USER_SQL}))
        ORDER BY le.id
        """,
        (account_id, *group_ids, ev.trade_date.isoformat(), ev.event_type, ev.dedup_key),
    ):
        detail = _detail_dict(row["detail"])
        theirs = str(detail.get("settlement_id") or "").strip()
        known = {classify_narration(ev.detail), classify_narration(detail)} - {
            KIND_UNCLEAR,
            KIND_UNKNOWN,
        }
        amount = abs(Decimal(row["amount"]))
        if (
            abs(Decimal(row["quantity"])) == abs(ev.quantity)
            and not (settlement and theirs)
            and len(known) < 2
            and not (amount and ev.amount and amount != abs(ev.amount))
        ):
            out.append((row, not row["active"]))
    return out


def _active_events_for_dedup(
    conn: sqlite3.Connection,
    source_kind: str,
    account_id: int,
    dedup_key: str,
) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT le.id, le.import_file_id, le.trade_date, le.quantity, le.amount, le.price,
               le.event_type, le.instrument_id
        FROM ledger_events le
        WHERE le.source_kind IN (SELECT value FROM json_each(?))
          AND le.account_id = ? AND le.dedup_key = ?
          AND le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        ORDER BY le.occurrence_index ASC, le.id ASC
        """,
        (json.dumps(dedup_sources(source_kind)), account_id, dedup_key),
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
    same = dedup_sources(source_kind)
    same_source = [r for r in active_matches if r["source_kind"] in same]
    others = [r for r in active_matches if r["source_kind"] not in same]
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
    """Original events edited or deleted during their import's current commit."""
    return conn.execute(
        f"""
        SELECT le.id, le.import_file_id FROM ledger_events le
        JOIN import_files f ON f.id = le.import_file_id
        WHERE le.source_kind IN (SELECT value FROM json_each(?))
          AND le.account_id = ? AND le.dedup_key = ?
          AND le.event_type != 'REVERSAL' AND {_REMOVED_BY_USER_SQL}
        ORDER BY le.occurrence_index ASC, le.id ASC
        """,
        (json.dumps(dedup_sources(source_kind)), account_id, dedup_key),
    ).fetchall()


def _user_suppressed_count_for_dedup(
    conn: sqlite3.Connection, source_kind: str, account_id: int, dedup_key: str
) -> int:
    return len(_user_suppressed_events_for_dedup(conn, source_kind, account_id, dedup_key))


def _suppressed_count_for_dedup(
    conn: sqlite3.Connection, source_kind: str, account_id: int, dedup_key: str
) -> int:
    """How many equal rows stay out: the user removed them, or another statement reverses them."""
    count = _user_suppressed_count_for_dedup(conn, source_kind, account_id, dedup_key)
    if source_kind in _FOLIO_CAS_SOURCES:
        count += _cancelled_counts(conn, account_id, dedup_key).get(dedup_key, 0)
    return count


_COMPANY_STOP_WORDS = frozenset(
    {
        "INC",
        "INCORPORATED",
        "CORP",
        "CORPORATION",
        "LTD",
        "LIMITED",
        "LLC",
        "PLC",
        "CO",
        "COMPANY",
        "THE",
        "HOLDINGS",
        "HOLDING",
        "GROUP",
        "TECHNOLOGIES",
        "TECHNOLOGY",
        "SYSTEMS",
        "SERVICES",
        "INTERNATIONAL",
        "GLOBAL",
        "ENTERPRISES",
        "SOLUTIONS",
        "FINANCIAL",
        "PARTNERS",
        "INDUSTRIES",
        "LP",
        "NV",
        "SA",
        "AG",
    }
)
_BROAD_LEADING_WORDS = frozenset(
    {
        "AMERICAN",
        "UNITED",
        "NATIONAL",
        "FIRST",
        "GENERAL",
        "STANDARD",
        "PACIFIC",
        "ATLANTIC",
        "WESTERN",
        "EASTERN",
        "NORTHERN",
        "SOUTHERN",
        "NEW",
        "ROYAL",
        "CAPITAL",
    }
)


def company_tokens_match_candidate(
    company_name: str | None,
    *,
    cand_ticker: str | None,
    cand_name: str | None,
) -> bool:
    """True when `cand_ticker` matches cleanly or all distinctive words of the shorter name match."""
    raw_company = str(company_name or "").strip().upper()
    if not raw_company:
        return False
    raw_tokens = re.findall(r"[A-Z0-9]+", raw_company)
    if not raw_tokens:
        return False
    ticker = str(cand_ticker or "").strip().upper()
    # One-letter tickers (V, F, S, T) only match when they are the entire name, so apostrophe-S
    # ("MCDONALD'S") or "T ROWE PRICE" never false-match ticker S or T.
    if ticker:
        if len(ticker) == 1:
            if raw_company == ticker:
                return True
        elif raw_company == ticker or ticker in raw_tokens:
            return True

    comp_words = [t for t in raw_tokens if t not in _COMPANY_STOP_WORDS]
    cand_words = [
        t for t in re.findall(r"[A-Z0-9]+", str(cand_name or "").upper()) if t not in _COMPANY_STOP_WORDS
    ]
    if not comp_words or not cand_words:
        return False
    # Require every distinctive word of the shorter name to match in order (and for multi-word
    # names sharing only a single prefix like "BANK OF ..." or "APPLIED ...", require at least two
    # matching words when both names have >=2 distinctive words).
    shorter = min(len(comp_words), len(cand_words))
    if shorter >= 2:
        return comp_words[:shorter] == cand_words[:shorter]
    # Single distinctive word on one side: must match leading word and not be a broad prefix.
    if comp_words[0] != cand_words[0]:
        return False
    return comp_words[0] not in _BROAD_LEADING_WORDS


def find_prior_usd_ticker_isin_pin(
    conn: sqlite3.Connection,
    *,
    ticker: str,
    currency: str,
    owner_pan: str | None = None,
) -> int | None:
    """Reuse an earlier confirmed link from an ISIN-less non-INR ticker to an ISIN-bearing share."""
    from chavanni.core.ledger.listing import _normalize_ticker

    want_t = _normalize_ticker(ticker)
    want_ccy = str(currency or "USD").strip().upper() or "USD"
    if not want_t or want_ccy == "INR":
        return None
    clean_pan = str(owner_pan or "").strip().upper() or None
    rows = conn.execute(
        """
        SELECT ic.content
        FROM import_commits ic
        JOIN import_files f ON f.id = ic.import_file_id
        WHERE f.status = 'committed'
          AND ic.seq = (
              SELECT MAX(ic2.seq) FROM import_commits ic2
              WHERE ic2.import_file_id = f.id
          )
        ORDER BY ic.seq DESC
        """
    ).fetchall()
    for r in rows:
        try:
            content = json.loads(str(r["content"] or "{}"))
        except (TypeError, ValueError):
            continue
        if not isinstance(content, dict):
            continue
        inst_ids = content.get("instrument_ids")
        stmt = content.get("statement")
        insts = stmt.get("instruments") if isinstance(stmt, dict) else None
        if not isinstance(inst_ids, dict) or not isinstance(insts, dict):
            continue
        if clean_pan:
            acc_ids = content.get("account_ids")
            if isinstance(acc_ids, dict) and acc_ids:
                owners = set()
                for aid in acc_ids.values():
                    arow = conn.execute(
                        "SELECT owner_pan FROM accounts WHERE id = ?", (int(aid),)
                    ).fetchone()
                    if arow and arow["owner_pan"]:
                        owners.add(str(arow["owner_pan"]).strip().upper())
                if owners and clean_pan not in owners:
                    continue
        for ikey, iid in inst_ids.items():
            spec = insts.get(ikey)
            if not isinstance(spec, dict):
                continue
            if str(spec.get("isin") or "").strip():
                continue
            if str(spec.get("currency") or "INR").strip().upper() != want_ccy:
                continue
            if _normalize_ticker(spec.get("ticker")) != want_t:
                continue
            cand = conn.execute(
                """
                SELECT id FROM instruments
                WHERE id = ? AND kind IN ('equity', 'etf')
                  AND upper(trim(coalesce(currency, 'INR'))) = ?
                  AND trim(coalesce(isin, '')) != ''
                """,
                (int(iid), want_ccy),
            ).fetchone()
            if cand is not None:
                return int(cand["id"])
    return None


def usd_equity_candidates_for_owner(
    conn: sqlite3.Connection,
    *,
    owner_pan: str | None = None,
    company_name: str | None = None,
) -> list[Any]:
    """Active USD equity/ETF holdings with a ticker or ISIN that a tickerless Cash row can link to."""
    from chavanni.core.ingest.models import InstrumentMatchCandidate

    clean_pan = str(owner_pan or "").strip().upper() or None
    if clean_pan:
        rows = conn.execute(
            """
            SELECT DISTINCT i.id, i.name, i.ticker, i.isin, i.exchange, i.currency
            FROM instruments i
            WHERE i.kind IN ('equity', 'etf')
              AND upper(trim(coalesce(i.currency, 'INR'))) != 'INR'
              AND (trim(coalesce(i.ticker, '')) != '' OR trim(coalesce(i.isin, '')) != '')
              AND (
                  EXISTS (
                      SELECT 1 FROM ledger_events le
                      JOIN accounts a ON a.id = le.account_id
                      WHERE le.instrument_id = i.id
                        AND a.status = 'active'
                        AND upper(trim(coalesce(a.owner_pan, ''))) = ?
                        AND le.event_type != 'REVERSAL'
                        AND NOT EXISTS (
                            SELECT 1 FROM ledger_events rev
                            WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
                        )
                  )
                  OR EXISTS (
                      SELECT 1 FROM statement_snapshots ss
                      JOIN accounts a ON a.id = ss.account_id
                      WHERE ss.instrument_id = i.id
                        AND a.status = 'active'
                        AND upper(trim(coalesce(a.owner_pan, ''))) = ?
                  )
              )
            ORDER BY upper(coalesce(i.ticker, i.name)), i.id
            """,
            (clean_pan, clean_pan),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT DISTINCT i.id, i.name, i.ticker, i.isin, i.exchange, i.currency
            FROM instruments i
            WHERE i.kind IN ('equity', 'etf')
              AND upper(trim(coalesce(i.currency, 'INR'))) != 'INR'
              AND (trim(coalesce(i.ticker, '')) != '' OR trim(coalesce(i.isin, '')) != '')
              AND (
                  EXISTS (
                      SELECT 1 FROM ledger_events le
                      JOIN accounts a ON a.id = le.account_id
                      WHERE le.instrument_id = i.id
                        AND a.status = 'active'
                        AND le.event_type != 'REVERSAL'
                        AND NOT EXISTS (
                            SELECT 1 FROM ledger_events rev
                            WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
                        )
                  )
                  OR EXISTS (
                      SELECT 1 FROM statement_snapshots ss
                      JOIN accounts a ON a.id = ss.account_id
                      WHERE ss.instrument_id = i.id
                        AND a.status = 'active'
                  )
              )
            ORDER BY upper(coalesce(i.ticker, i.name)), i.id
            """
        ).fetchall()

    company_tokens = {
        tok
        for tok in re.findall(r"[A-Z0-9]+", str(company_name or "").upper())
        if len(tok) >= 2
    }

    def _rank(r: sqlite3.Row) -> tuple[int, str, int]:
        ticker = str(r["ticker"] or "").strip().upper()
        name = str(r["name"] or "").strip().upper()
        hit = 0 if (ticker and ticker in company_tokens) or any(
            t in name for t in company_tokens
        ) else 1
        return (hit, ticker or name, int(r["id"]))

    sorted_rows = sorted(rows, key=_rank)
    return [
        InstrumentMatchCandidate(
            instrument_id=int(r["id"]),
            name=str(r["name"]),
            ticker=str(r["ticker"]).strip() if r["ticker"] else None,
            isin=str(r["isin"]).strip() if r["isin"] else None,
            exchange=str(r["exchange"]).strip() if r["exchange"] else None,
            currency=str(r["currency"] or "USD").strip().upper() or "USD",
        )
        for r in sorted_rows
    ]


def find_tickerless_usd_company_matches(
    conn: sqlite3.Connection,
    *,
    owner_pan: str | None = None,
) -> list[Any]:
    """Active tickerless/ISIN-less USD equities (e.g. saved earlier from E*TRADE Cash)."""
    from chavanni.core.ingest.models import InstrumentMatchCandidate

    clean_pan = str(owner_pan or "").strip().upper() or None
    if clean_pan:
        rows = conn.execute(
            """
            SELECT DISTINCT i.id, i.name, i.ticker, i.isin, i.exchange, i.currency
            FROM instruments i
            WHERE i.kind IN ('equity', 'etf')
              AND upper(trim(coalesce(i.currency, 'INR'))) != 'INR'
              AND trim(coalesce(i.ticker, '')) = ''
              AND trim(coalesce(i.isin, '')) = ''
              AND EXISTS (
                  SELECT 1 FROM ledger_events le
                  JOIN accounts a ON a.id = le.account_id
                  WHERE le.instrument_id = i.id
                    AND a.status = 'active'
                    AND upper(trim(coalesce(a.owner_pan, ''))) = ?
                    AND le.event_type != 'REVERSAL'
                    AND NOT EXISTS (
                        SELECT 1 FROM ledger_events rev
                        WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
                    )
              )
            ORDER BY upper(i.name), i.id
            """,
            (clean_pan,),
        ).fetchall()
    else:
        rows = conn.execute(
            """
            SELECT DISTINCT i.id, i.name, i.ticker, i.isin, i.exchange, i.currency
            FROM instruments i
            WHERE i.kind IN ('equity', 'etf')
              AND upper(trim(coalesce(i.currency, 'INR'))) != 'INR'
              AND trim(coalesce(i.ticker, '')) = ''
              AND trim(coalesce(i.isin, '')) = ''
              AND EXISTS (
                  SELECT 1 FROM ledger_events le
                  JOIN accounts a ON a.id = le.account_id
                  WHERE le.instrument_id = i.id
                    AND a.status = 'active'
                    AND le.event_type != 'REVERSAL'
                    AND NOT EXISTS (
                        SELECT 1 FROM ledger_events rev
                        WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
                    )
              )
            ORDER BY upper(i.name), i.id
            """
        ).fetchall()
    return [
        InstrumentMatchCandidate(
            instrument_id=int(r["id"]),
            name=str(r["name"]),
            ticker=None,
            isin=None,
            exchange=str(r["exchange"]).strip() if r["exchange"] else None,
            currency=str(r["currency"] or "USD").strip().upper() or "USD",
        )
        for r in rows
    ]


def find_prior_cash_company_pin(
    conn: sqlite3.Connection,
    *,
    company_key: str,
    owner_pan: str | None = None,
) -> int | None:
    """Reuse a confirmed E*TRADE Cash company -> USD share link from an active committed import."""
    clean_key = str(company_key or "").strip().upper()
    if not clean_key:
        return None
    clean_pan = str(owner_pan or "").strip().upper() or None
    rows = conn.execute(
        """
        SELECT ic.content
        FROM import_commits ic
        JOIN import_files f ON f.id = ic.import_file_id
        WHERE f.status = 'committed'
          AND f.source_kind = 'etrade_cash_transactions'
          AND ic.seq = (
              SELECT MAX(ic2.seq) FROM import_commits ic2
              WHERE ic2.import_file_id = f.id
          )
        ORDER BY ic.seq DESC
        """
    ).fetchall()
    inst_key = f"ETRADE_CO:{clean_key}"
    for r in rows:
        try:
            content = json.loads(str(r["content"] or "{}"))
        except (TypeError, ValueError):
            continue
        if not isinstance(content, dict):
            continue
        inst_ids = content.get("instrument_ids")
        if not isinstance(inst_ids, dict) or inst_key not in inst_ids:
            continue
        if clean_pan:
            acc_ids = content.get("account_ids")
            if isinstance(acc_ids, dict) and acc_ids:
                owners = set()
                for aid in acc_ids.values():
                    arow = conn.execute(
                        "SELECT owner_pan FROM accounts WHERE id = ?", (int(aid),)
                    ).fetchone()
                    if arow and arow["owner_pan"]:
                        owners.add(str(arow["owner_pan"]).strip().upper())
                if owners and clean_pan not in owners:
                    continue
        target_id = int(inst_ids[inst_key])
        cand = conn.execute(
            """
            SELECT id, kind, currency FROM instruments
            WHERE id = ? AND kind IN ('equity', 'etf')
              AND upper(trim(coalesce(currency, 'INR'))) != 'INR'
            """,
            (target_id,),
        ).fetchone()
        if cand is not None:
            return int(cand["id"])
    return None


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
        SELECT le.id, le.account_id, le.dedup_key, le.event_type, le.trade_date,
               le.quantity, le.price, le.amount, le.fees, le.currency, le.detail,
               a.institution, a.external_id
        FROM ledger_events le
        JOIN accounts a ON a.id = le.account_id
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
        from chavanni.core.rsu import rsu_linked_vest_key, rsu_vest_key

        incoming_rsu_key = rsu_vest_key(ev.detail) or rsu_linked_vest_key(ev.detail)
        existing_rsu_key = rsu_vest_key(sdetail) or rsu_linked_vest_key(sdetail)
        # Skip same-day conflicts when both rows carry external keys or both carry manual "rsu:"
        # keys; only flag when one side is manual and the other is an imported external key.
        if (
            incoming_rsu_key
            and existing_rsu_key
            and incoming_rsu_key != existing_rsu_key
            and incoming_rsu_key.startswith("rsu:") == existing_rsu_key.startswith("rsu:")
        ):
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
        # a possible copy of a purchase.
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
               le.price, le.amount, le.fees, le.currency, le.detail,
               a.institution, a.external_id,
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


def _conflict_row_stable_key(row: sqlite3.Row) -> tuple[object, ...]:
    """A database-order independent tie key for one stored ledger row."""
    keys = set(row.keys())

    def text(name: str) -> str:
        if name not in keys:
            return ""
        value = row[name]
        return "" if value is None else str(value)

    return (
        text("trade_date"),
        text("event_type"),
        text("institution"),
        text("external_id"),
        text("quantity"),
        text("price"),
        text("amount"),
        text("fees"),
        text("currency"),
        text("detail"),
        int(row["id"]),
    )


def _best_conflict_assignment(
    entries: Sequence[tuple[int, ParsedEvent, Sequence[sqlite3.Row], Sequence[sqlite3.Row]]],
    reserved_ids: Collection[int],
) -> dict[int, tuple[sqlite3.Row, bool]]:
    """Assign each file row at most one stored row, and each stored row at most one file row.

    Rows compete only through the candidate lists already found for the same fund/share, units
    and type. Maximises the number of matched file rows, then prefers same-date and nearest-date
    matches (and an own-account match on a tie), with stable content tie-breaking. Never depends
    on file row order or database id order except for truly identical stored rows.

    Equal rows are solved together as capacities between groups, so a month of equal daily rows
    is a small network instead of one shortest-path search per row. Groups contain only rows whose
    edges have identical costs and candidate relations; the general grouped min-cost flow gives
    the same matching (and the same deterministic row pairing) as solving every row separately.
    """
    reserved = {int(i) for i in reserved_ids}
    if not entries:
        return {}

    right_meta: dict[int, tuple] = {}
    right_rows: dict[int, sqlite3.Row] = {}

    def right_info(row: sqlite3.Row) -> tuple[int, tuple]:
        sid = int(row["id"])
        meta = right_meta.get(sid)
        if meta is not None:
            return sid, meta
        keys = set(row.keys())

        def text(name: str) -> str:
            if name not in keys:
                return ""
            value = row[name]
            return "" if value is None else str(value)

        date_text = text("trade_date")
        has_date = "trade_date" in keys
        day = None
        if has_date:
            try:
                day = date.fromisoformat(date_text)
            except ValueError:
                day = None
        try:
            qty_abs: Decimal | None = abs(Decimal(text("quantity")))
        except Exception:  # noqa: BLE001
            qty_abs = None
        detail_raw = text("detail")
        try:
            detail = json.loads(detail_raw or "{}")
        except (TypeError, ValueError):
            detail = {}
        trade_id = (
            str(detail.get("trade_id") or "").strip() if isinstance(detail, dict) else ""
        )
        stable = _conflict_row_stable_key(row)
        meta = (
            text("event_type"),
            day,
            has_date,
            qty_abs,
            trade_id,
            stable,
        )
        right_meta[sid] = meta
        right_rows[sid] = row
        return sid, meta

    def left_key_of(row_idx: int, ev: ParsedEvent) -> tuple[object, ...]:
        try:
            detail_text = json.dumps(
                ev.detail, sort_keys=True, separators=(",", ":"), default=str
            )
        except (TypeError, ValueError):
            detail_text = str(ev.detail)
        return (
            ev.trade_date.isoformat(),
            ev.event_type,
            str(ev.quantity),
            str(ev.amount),
            str(ev.price),
            str(ev.fees),
            ev.currency,
            ev.dedup_key,
            ev.occurrence_index,
            ev.account_key,
            detail_text,
            row_idx,
        )

    # Very small inputs keep one node per row, which is exactly the old solver's node order and
    # path choices. Larger inputs group identical rows and solve capacities, which is much faster
    # for many equal rows while giving the same optimal matching.
    group_rows = len(entries) > 64
    # Group identical file rows before touching their candidate lists. Preview caches each
    # candidate list by row signature, so equal rows share the same list objects.
    groups_map: dict[tuple[object, ...], dict[str, object]] = {}
    for row_idx, ev, own_rows, other_rows in entries:
        if not own_rows and not other_rows:
            continue
        trade_id = str((ev.detail or {}).get("trade_id") or "").strip()
        group_key = (
            ev.trade_date,
            ev.event_type,
            abs(ev.quantity),
            trade_id,
            id(own_rows) if own_rows else 0,
            id(other_rows) if other_rows else 0,
            row_idx if not group_rows else 0,
        )
        rec = groups_map.get(group_key)
        if rec is None:
            rec = {
                "own": own_rows,
                "other": other_rows,
                "items": [],
                "key": group_key,
            }
            groups_map[group_key] = rec
        rec["items"].append((row_idx, ev, left_key_of(row_idx, ev)))

    active_groups: list[dict[str, object]] = []
    total_edges = 0
    for rec in groups_map.values():
        items = rec["items"]
        ev = items[0][1]  # type: ignore[index]
        own_rows = rec["own"]
        other_rows = rec["other"]
        found: dict[int, tuple[sqlite3.Row, bool, int, tuple[int, int, int, int, int]]] = {}
        left_tid = str((ev.detail or {}).get("trade_id") or "").strip()
        for own_flag, rows in ((True, own_rows), (False, other_rows)):
            for row in rows:  # type: ignore[union-attr]
                sid, meta = right_info(row)
                if sid in reserved:
                    continue
                right_type, day, has_date, qty_abs, right_tid, stable = meta
                if has_date:
                    dist = abs((day - ev.trade_date).days) if day is not None else 3
                else:
                    dist = 0 if own_flag else 3
                current = found.get(sid)
                if current is not None:
                    cur_row, cur_own, cur_dist, _cur_attr = current
                    if not (dist, not own_flag, stable) < (
                        cur_dist,
                        not cur_own,
                        right_meta[sid][5],
                    ):
                        continue
                source_rank = 0 if own_flag else 1
                units_rank = 0 if qty_abs is None or qty_abs == abs(ev.quantity) else 1
                type_rank = 0 if right_type == ev.event_type else 1
                trade_rank = 0 if (left_tid and right_tid and left_tid == right_tid) else 1
                found[sid] = (
                    row,
                    own_flag,
                    dist,
                    (dist, source_rank, units_rank, type_rank, trade_rank),
                )
        if not found:
            continue
        count = len(items)  # type: ignore[arg-type]
        total_edges += len(found) * count
        min_left_key = min(item[2] for item in items)  # type: ignore[union-attr]
        active_groups.append(
            {
                "items": items,
                "found": found,
                "count": count,
                "min_left_key": min_left_key,
            }
        )
    if not active_groups:
        return {}
    active_groups.sort(key=lambda rec: rec["min_left_key"])  # type: ignore[arg-type,return-value]
    for lg_idx, rec in enumerate(active_groups):
        rec["index"] = lg_idx

    # Group stored rows that have identical candidate relations and edge costs to every file
    # group. Different ids/details can share a group; the stable key is used when pairing back.
    right_incidence: dict[int, list[tuple[int, tuple[int, int, int, int, int]]]] = defaultdict(list)
    for rec in active_groups:
        lg_idx = rec["index"]
        for sid, (_row, _own, _dist, attr) in rec["found"].items():  # type: ignore[union-attr]
            right_incidence[sid].append((lg_idx, attr))
    right_groups: list[dict[str, object]] = []
    if group_rows:
        right_groups_map: dict[tuple[object, ...], list[int]] = {}
        for sid, inc in right_incidence.items():
            inc.sort(key=lambda pair: pair[0])
            signature = tuple(inc)
            meta = right_meta[sid]
            rkey = (signature, meta[5][:9])
            right_groups_map.setdefault(rkey, []).append(sid)
        for sids in right_groups_map.values():
            sids.sort(key=lambda sid: right_meta[sid][5])
            right_groups.append(
                {
                    "sids": sids,
                    "count": len(sids),
                    "min_stable": min(right_meta[sid][5] for sid in sids),
                }
            )
    else:
        for sid in right_incidence:
            right_groups.append(
                {
                    "sids": [sid],
                    "count": 1,
                    "min_stable": right_meta[sid][5],
                }
            )
    right_groups.sort(key=lambda rec: rec["min_stable"])  # type: ignore[arg-type,return-value]
    for rg_idx, rec in enumerate(right_groups):
        rec["index"] = rg_idx
    sid_to_rg = {
        sid: int(rec["index"]) for rec in right_groups for sid in rec["sids"]  # type: ignore[union-attr]
    }

    tie_base = max(1, 15 * max(1, total_edges) + 1)
    card_base = max(1, (2 * max(1, total_edges) * tie_base) + 1)

    edges_by_left: dict[int, list[tuple[int, int, tuple[object, ...], bool]]] = {}
    left_neighbors: dict[int, set[int]] = defaultdict(set)
    right_neighbors: dict[int, set[int]] = defaultdict(set)
    for rec in active_groups:
        lg_idx = int(rec["index"])
        by_rg: dict[int, tuple[tuple[int, int, int, int, int], bool]] = {}
        for sid, (_row, own, _dist, attr) in rec["found"].items():  # type: ignore[union-attr]
            rg_idx = sid_to_rg[sid]
            prev_edge = by_rg.get(rg_idx)
            if prev_edge is None:
                by_rg[rg_idx] = (attr, own)
        edges: list[tuple[int, int, tuple[object, ...], bool]] = []
        for rg_idx, (attr, own) in by_rg.items():
            dist, source_rank, units_rank, type_rank, trade_rank = attr
            tie = (
                (((source_rank * 2 + units_rank) * 2 + type_rank) * 2) + trade_rank
            )
            same_date_cost = 0 if dist == 0 else card_base
            cost = same_date_cost + dist * tie_base + tie
            priority = (dist, right_groups[rg_idx]["min_stable"])
            edges.append((rg_idx, cost, priority, own))
            left_neighbors[lg_idx].add(rg_idx)
            right_neighbors[rg_idx].add(lg_idx)
        edges.sort(key=lambda item: (item[2], item[0]))
        edges_by_left[lg_idx] = edges

    # Components keep each flow graph small.
    adjacency: dict[tuple[str, int], set[tuple[str, int]]] = {}
    for lg_idx, rgs in left_neighbors.items():
        node = ("l", lg_idx)
        adjacency.setdefault(node, set())
        for rg_idx in rgs:
            rnode = ("r", rg_idx)
            adjacency[node].add(rnode)
            adjacency.setdefault(rnode, set()).add(node)
    seen: set[tuple[str, int]] = set()
    result: dict[int, tuple[sqlite3.Row, bool]] = {}
    for start in sorted(adjacency, key=lambda node: (node[0], node[1])):
        if start in seen:
            continue
        stack = [start]
        comp: list[tuple[str, int]] = []
        seen.add(start)
        while stack:
            node = stack.pop()
            comp.append(node)
            for nxt in adjacency[node]:
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        comp_left = sorted(n[1] for n in comp if n[0] == "l")
        comp_right = sorted(n[1] for n in comp if n[0] == "r")
        if not comp_left or not comp_right:
            continue
        left_pos = {lg: i + 1 for i, lg in enumerate(comp_left)}
        right_pos = {rg: len(comp_left) + i + 1 for i, rg in enumerate(comp_right)}
        node_count = len(comp_left) + len(comp_right) + 2
        source, sink = 0, node_count - 1
        graph: list[list[list[int]]] = [[] for _ in range(node_count)]

        def add_edge(
            u: int, v: int, cap: int, cost: int, _graph=graph
        ) -> list[int]:
            forward = [v, len(_graph[v]), cap, cost]
            backward = [u, len(_graph[u]), 0, -cost]
            _graph[u].append(forward)
            _graph[v].append(backward)
            return forward

        for lg in comp_left:
            add_edge(source, left_pos[lg], int(active_groups[lg]["count"]), 0)
        for rg in comp_right:
            add_edge(right_pos[rg], sink, int(right_groups[rg]["count"]), 0)
        edge_refs: list[tuple[int, int, int, list[int], bool]] = []
        for lg in comp_left:
            for rg_idx, cost, _priority, own in edges_by_left[lg]:
                if rg_idx not in right_pos:
                    continue
                cap = min(
                    int(active_groups[lg]["count"]), int(right_groups[rg_idx]["count"])
                )
                edge = add_edge(left_pos[lg], right_pos[rg_idx], cap, cost)
                edge_refs.append((lg, rg_idx, cap, edge, own))
        potential = [0] * node_count
        inf = 10**18
        while True:
            dist_arr = [inf] * node_count
            prev_node = [-1] * node_count
            prev_edge: list[list[int] | None] = [None] * node_count
            dist_arr[source] = 0
            heap: list[tuple[int, int]] = [(0, source)]
            while heap:
                d, u = heapq.heappop(heap)
                if d != dist_arr[u]:
                    continue
                for edge in graph[u]:
                    v, _rev, cap, cost = edge
                    if cap <= 0:
                        continue
                    nd = d + cost + potential[u] - potential[v]
                    if nd < dist_arr[v]:
                        dist_arr[v] = nd
                        prev_node[v] = u
                        prev_edge[v] = edge
                        heapq.heappush(heap, (nd, v))
            if dist_arr[sink] >= inf:
                break
            for i in range(node_count):
                if dist_arr[i] < inf:
                    potential[i] += dist_arr[i]
            if not group_rows:
                aug = inf
                v = sink
                while v != source:
                    edge = prev_edge[v]
                    assert edge is not None
                    if edge[2] < aug:
                        aug = edge[2]
                    v = prev_node[v]
                v = sink
                while v != source:
                    u = prev_node[v]
                    edge = prev_edge[v]
                    assert edge is not None
                    edge[2] -= aug
                    graph[v][edge[1]][2] += aug
                    v = u
                continue
            # Grouped networks send a blocking flow through every zero-reduced-cost shortest
            # path of this distance level before running Dijkstra again.
            while True:
                level = [-1] * node_count
                level[source] = 0
                queue = [source]
                for u in queue:
                    for edge in graph[u]:
                        v = edge[0]
                        if (
                            edge[2] > 0
                            and level[v] < 0
                            and edge[3] + potential[u] - potential[v] == 0
                        ):
                            level[v] = level[u] + 1
                            queue.append(v)
                if level[sink] < 0:
                    break
                it = [0] * node_count
                while True:
                    nodes = [source]
                    path: list[list[int]] = []
                    pushed = 0
                    while nodes:
                        u = nodes[-1]
                        if u == sink:
                            aug = inf
                            for edge in path:
                                if edge[2] < aug:
                                    aug = edge[2]
                            for edge in path:
                                edge[2] -= aug
                                graph[edge[0]][edge[1]][2] += aug
                            pushed = aug
                            break
                        advanced = False
                        while it[u] < len(graph[u]):
                            edge = graph[u][it[u]]
                            v = edge[0]
                            if (
                                edge[2] > 0
                                and level[v] == level[u] + 1
                                and edge[3] + potential[u] - potential[v] == 0
                            ):
                                path.append(edge)
                                nodes.append(v)
                                advanced = True
                                break
                            it[u] += 1
                        if advanced:
                            continue
                        nodes.pop()
                        if nodes:
                            path.pop()
                            it[nodes[-1]] += 1
                    if pushed == 0:
                        break

        flow: dict[int, dict[int, int]] = defaultdict(dict)
        edge_own: dict[tuple[int, int], bool] = {}
        for lg, rg_idx, orig_cap, edge, own in edge_refs:
            used = orig_cap - edge[2]
            if used > 0:
                flow[lg][rg_idx] = used
                edge_own[(lg, rg_idx)] = own
        # Which actual rows are matched: within identical groups the lexicographically first
        # rows in the old solver's order (left rows by left_key, right rows by stable key).
        # Pair each group's matched left rows with its right-group flow units in edge-cost order,
        # then give each right group's rows, by stable key, to its cheapest / earliest consumers.
        cost_by_edge: dict[tuple[int, int], int] = {}
        for lg in comp_left:
            for rg_idx, cost, _priority, _own in edges_by_left[lg]:
                cost_by_edge[(lg, rg_idx)] = cost
        consumers: dict[int, list[tuple[int, tuple[object, ...], tuple[object, ...], int, bool]]] = defaultdict(list)
        for lg in comp_left:
            rec = active_groups[lg]
            total_used = sum(flow.get(lg, {}).values())
            if total_used <= 0:
                continue
            items = sorted(rec["items"], key=lambda item: item[2])  # type: ignore[arg-type,index]
            units: list[tuple[int, int, bool]] = []
            for rg_idx, used in flow[lg].items():
                cost = cost_by_edge[(lg, rg_idx)]
                own = edge_own[(lg, rg_idx)]
                for _ in range(used):
                    units.append((rg_idx, cost, own))
            units.sort(
                key=lambda unit: (
                    unit[1],
                    right_groups[unit[0]]["min_stable"],  # type: ignore[index]
                    unit[0],
                )
            )
            for (row_idx, _ev, lkey), (rg_idx, cost, own) in zip(
                items[:total_used], units, strict=True
            ):
                consumers[rg_idx].append(
                    (lg, lkey, (row_idx, cost, own), cost, own)
                )
        # Re-sort each right group's consumers and assign its sorted row ids.
        for rg_idx, pairs in consumers.items():
            sids = list(right_groups[rg_idx]["sids"])  # type: ignore[arg-type]
            pairs.sort(key=lambda p: (p[3], p[1], p[0]))
            for sid, (_lg, _lkey, (row_idx, _cost, own), _c2, _own2) in zip(
                sids, pairs, strict=False
            ):
                result[row_idx] = (right_rows[sid], own)
    return result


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
    same transaction.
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

