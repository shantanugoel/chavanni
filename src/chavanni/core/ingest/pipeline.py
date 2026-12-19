"""Two-step preview/commit ingestion pipeline and import reversal."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import sqlite3
from collections import defaultdict, deque
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import partial
from typing import Any

from chavanni.core.clock import today_ist
from chavanni.core.config import Config
from chavanni.core.db import migrate as migrations
from chavanni.core.db.connect import write_tx
from chavanni.core.export_format import (
    EXPORT_SOURCE_KIND,
    LEDGER_CSV_SPREADSHEET_MESSAGE,
    looks_like_exported_ledger_csv,
)
from chavanni.core.ingest.depository import (
    BROKER_EVENT_TYPES,
    DEPOSITORY_EVENT_TYPES,
    QUESTION_CREDIT,
    CapturedState,
    IncomingRow,
    LiveState,
    StoredSettlement,
    capture_live_state,
    capture_state,
    depository_event_identity,
    group_question_kind,
    group_reason,
    load_accounts,
    qty_text,
    question_kind_for,
    select_settled_rows,
    snapshot_without_rows,
    stored_settlements_from_states,
    trade_text,
)
from chavanni.core.ingest.models import (
    DepositoryGroupPreview,
    DiffEvent,
    GroupSnapshot,
    ImportPreview,
    ImportResult,
    IngestionError,
    ParsedAccount,
    ParsedEvent,
    ParsedInstrument,
    ParsedSnapshot,
    ParsedStatement,
    PasswordRequiredError,
    ReverseImportResult,
    SettledDepositoryRow,
    UnconfirmedAccount,
    UndoDecision,
    statement_from_json,
    statement_to_json,
)
from chavanni.core.ingest.parsers.cas_pdf import normalize_folio, parse_cas_pdf
from chavanni.core.ingest.parsers.cdsl_dpc9 import parse_cdsl_csv, parse_cdsl_dpc9
from chavanni.core.ingest.parsers.chavanni_csv import parse_chavanni_csv
from chavanni.core.ingest.parsers.zerodha import parse_zerodha_tradebook
from chavanni.core.ledger.models import Account
from chavanni.core.ledger.mutations import (
    _save_ignored_instruments,
    delete_events,
    edit_event,
    list_ignored_instruments,
    match_ignored_instrument,
    remove_instrument_events,
)
from chavanni.core.ledger.quality import (
    folio_covers,
    folio_parts,
    normalize_demat_id,
    statement_display_amount,
)
from chavanni.core.ledger.settlement import (
    DEPOSITORY_ACCOUNT_KINDS,
    DEPOSITORY_TXN_KEY,
    USER_ADDED_KEY,
    is_depository_row,
)
from chavanni.core.ledger.user_actions import (
    account_states,
    action_checksum,
    commit_checksum,
    commits_scope,
    content_checksum,
    detail_of_row,
    forget_saved,
    next_seq,
    note_saved,
    row_values,
    saved_sets_off,
)
from chavanni.core.ledger_export import (
    build_export_preview,
    commit_ledger_export,
    is_export_zip,
    parse_ledger_export,
)
from chavanni.core.log_redaction import redact_pans
from chavanni.core.secrets import get_secret, list_secret_names, mask_pan
from chavanni.core.tax.bonus_stripping import statement_bonus_preview_messages

MAX_UPLOAD_BYTES = 50 * 1024 * 1024  # 50 MB
PAN_FORMAT_RE = re.compile(r"^[A-Z]{5}\d{4}[A-Z]$")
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


def _is_cdsl_csv_head(head: str) -> bool:
    if "central depository services" in head or "bo id" in head or "boid" in head:
        if "isin" in head or "holding" in head or "debit/credit" in head or "dr/cr" in head:
            return True
    if "free quantity" in head or "total holding quantity" in head:
        return True
    if "isin" in head and ("debit/credit" in head or "dr/cr" in head) and (
        "txn date" in head or "transaction date" in head or "settlement id" in head
    ):
        return True
    return False


def detect_and_parse(
    raw_bytes: bytes,
    filename: str,
    *,
    password: str | None = None,
    source_kind: str | None = None,
) -> ParsedStatement:
    """Detect statement format from explicit override or extension/content and parse."""
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise IngestionError(f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB upload cap.")
    if not raw_bytes:
        raise IngestionError("Uploaded file is empty.")
    if looks_like_exported_ledger_csv(raw_bytes):
        raise IngestionError(LEDGER_CSV_SPREADSHEET_MESSAGE)

    lower_name = filename.lower()
    kind = source_kind.strip().lower() if source_kind and source_kind.strip() else None

    if kind is not None:
        if kind in ("cas", "cas_cams", "cas_kfintech", "cas_nsdl", "cas_cdsl"):
            return parse_cas_pdf(raw_bytes, password=password)
        if kind == "zerodha_xlsx":
            return parse_zerodha_tradebook(raw_bytes, is_xlsx=True, filename=filename)
        if kind == "zerodha_tradebook":
            is_xlsx = lower_name.endswith(".xlsx") or raw_bytes[:4] == b"PK\x03\x04"
            return parse_zerodha_tradebook(raw_bytes, is_xlsx=is_xlsx, filename=filename)
        if kind == "cdsl_csv":
            return parse_cdsl_csv(raw_bytes)
        if kind == "cdsl_dpc9":
            return parse_cdsl_dpc9(raw_bytes)
        if kind == "chavanni_csv":
            return parse_chavanni_csv(raw_bytes)
        raise IngestionError(f"Unsupported source_kind '{source_kind}'.")

    if lower_name.endswith(".pdf") or raw_bytes.lstrip()[:5] == b"%PDF-":
        return parse_cas_pdf(raw_bytes, password=password)

    if lower_name.endswith(".xlsx"):
        return parse_zerodha_tradebook(raw_bytes, is_xlsx=True, filename=filename)

    if lower_name.endswith(".xls"):
        if raw_bytes[:4] == b"PK\x03\x04":
            return parse_zerodha_tradebook(raw_bytes, is_xlsx=True, filename=filename)
        raise IngestionError(
            "Legacy .xls format is not supported directly. Please download/save as .xlsx or .csv from Zerodha Console."
        )

    if lower_name.endswith(".dpc9") or raw_bytes.lstrip(b"\xef\xbb\xbf \t\r\n")[:3] == b"01~":
        return parse_cdsl_dpc9(raw_bytes)

    if lower_name.endswith(".csv") or lower_name.endswith(".txt"):
        head = raw_bytes[:32768].decode("utf-8-sig", errors="replace").lower()
        if (
            ("symbol" in head or "trading symbol" in head or "scrip" in head)
            and (
                "trade_date" in head
                or "trade date" in head
                or "trade-date" in head
                or "order_execution_time" in head
                or "execution time" in head
            )
            and (
                "trade_type" in head
                or "trade type" in head
                or "buy/sell" in head
                or "trade_id" in head
                or "trade id" in head
            )
        ):
            return parse_zerodha_tradebook(raw_bytes, is_xlsx=False, filename=filename)
        if _is_cdsl_csv_head(head):
            return parse_cdsl_csv(raw_bytes)
        return parse_chavanni_csv(raw_bytes)

    raise IngestionError(
        f"Unrecognized file format for '{filename}'. Supported: CAS PDF, Zerodha CSV/XLSX, CDSL DPC9/CSV, Chavanni CSV."
    )


def _split_folio(ext_id: str) -> tuple[str, str]:
    norm = normalize_folio(ext_id).upper()
    if "/" in norm:
        base_raw, suffix_raw = norm.split("/", 1)
    else:
        base_raw, suffix_raw = norm, ""
    base = base_raw.strip().lstrip("0") or base_raw.strip()
    suf = suffix_raw.strip().lstrip("0")
    return base, suf


def _amc_first_token(inst: str) -> str:
    tokens = [t for t in inst.strip().lower().split() if t]
    return tokens[0] if tokens else ""


def _preferred_folio_external(old: str, new: str) -> str:
    """A deterministic label when a no-suffix and a full folio (or their zero-padded forms) merge."""
    op = folio_parts(old)
    np = folio_parts(new)
    if op is None or np is None:
        return old
    if op[1] and not np[1]:
        return old
    if np[1] and not op[1]:
        return new
    if op[1] == "" and np[1] == "" and op[0] == np[0]:
        return np[0]
    return old


def _preferred_institution(old: str, new: str) -> str:
    generic = {"", "mutual fund", "unknown"}
    if old.strip().lower() in generic and new.strip().lower() not in generic:
        return new
    return old


def _find_existing_account(conn: sqlite3.Connection, acc: ParsedAccount) -> sqlite3.Row | None:
    row = conn.execute(
        """
        SELECT * FROM accounts
        WHERE kind = ? AND institution = ? AND external_id = ? AND status = 'active'
        """,
        (acc.kind, acc.institution, acc.external_id),
    ).fetchone()
    if row is not None:
        return row

    if acc.kind in ("demat", "broker") and acc.institution in ("CDSL", "NSDL"):
        wanted = normalize_demat_id(acc.external_id)
        if wanted:
            for cand in conn.execute(
                "SELECT * FROM accounts WHERE kind = ? AND status = 'active'", (acc.kind,)
            ).fetchall():
                if cand["institution"] in ("CDSL", "NSDL") and normalize_demat_id(cand["external_id"]) == wanted:
                    if acc.detected_pan and cand["owner_pan"] and acc.detected_pan != cand["owner_pan"]:
                        if acc.holding_pattern != "joint":
                            continue
                    return cand

    if acc.kind == "mf_folio":
        parts = folio_parts(acc.external_id)
        amc_tok = _amc_first_token(acc.institution)
        candidates = conn.execute(
            "SELECT * FROM accounts WHERE kind = 'mf_folio' AND status = 'active' ORDER BY id"
        ).fetchall()
        generic_amcs = {"mutual fund", "unknown", ""}
        is_acc_generic = acc.institution.strip().lower() in generic_amcs
        eligible: list[tuple[sqlite3.Row, tuple[str, str] | None]] = []
        for cand in candidates:
            cand_tok = _amc_first_token(cand["institution"])
            is_cand_generic = cand["institution"].strip().lower() in generic_amcs
            if acc.detected_pan and cand["owner_pan"] and acc.detected_pan != cand["owner_pan"]:
                if acc.holding_pattern != "joint":
                    continue
            if not (is_acc_generic or is_cand_generic or (amc_tok and cand_tok == amc_tok)):
                continue
            eligible.append((cand, folio_parts(cand["external_id"])))
        if parts is None:
            for cand, cand_parts in eligible:
                if cand_parts is None:
                    return cand
            return None
        # A folio number is its own account: no-suffix and suffixed numbers stay apart at import.
        # The replay compares and moves lots between covering folios (fix122d point 3).
        for cand, cand_parts in eligible:
            if cand_parts == parts:
                return cand
    return None


def _find_existing_instrument(conn: sqlite3.Connection, inst: ParsedInstrument) -> sqlite3.Row | None:
    if inst.isin:
        row = conn.execute("SELECT * FROM instruments WHERE isin = ?", (inst.isin,)).fetchone()
        if row:
            return row
    if inst.amfi_code:
        row = conn.execute("SELECT * FROM instruments WHERE amfi_code = ?", (inst.amfi_code,)).fetchone()
        if row:
            return row
    if inst.ticker:
        row = conn.execute(
            "SELECT * FROM instruments WHERE ticker = ? AND kind = ?",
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
) -> list[sqlite3.Row]:
    """Active same-day rows of the same type in the account under another dedup key."""
    incoming_trade_id = str(ev.detail.get("trade_id") or "").strip()
    found = []
    for srow in conn.execute(
        """
        SELECT le.id, le.account_id, le.dedup_key, le.quantity, le.amount, le.detail
        FROM ledger_events le
        WHERE le.account_id = ? AND le.instrument_id = ?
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
        (account_id, instrument_id, ev.trade_date.isoformat(), ev.event_type, ev.dedup_key),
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
    params: list[object] = [
        pan,
        instrument_id,
        (ev.trade_date - timedelta(days=2)).isoformat(),
        (ev.trade_date + timedelta(days=2)).isoformat(),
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
          AND le.instrument_id = ?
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


def _tradebook_replaces_detailed_cas_folio_purchase(
    conn: sqlite3.Connection,
    *,
    source_kind: str,
    ev: ParsedEvent,
    existing_event_id: int,
) -> bool:
    """A tradebook purchase that is the same purchase as a detailed CAS folio row.

    The two import orders must keep one copy of the purchase: the broker's row (which later sales
    can use). Replacing the CAS copy with the tradebook row gives that result in either order.
    """
    if source_kind != "zerodha_tradebook" or ev.event_type != "BUY":
        return False
    row = conn.execute(
        """
        SELECT le.event_type, le.trade_date, le.quantity, le.amount, le.source_kind,
               json_extract(le.detail, '$.opening_balance_only') AS opening,
               json_extract(le.detail, '$.demat_opening_balance') AS demat_open,
               a.kind AS account_kind
        FROM ledger_events le
        JOIN accounts a ON a.id = le.account_id
        WHERE le.id = ? AND le.event_type != 'REVERSAL'
        """,
        (existing_event_id,),
    ).fetchone()
    if row is None:
        return False
    if (
        row["event_type"] != "BUY"
        or row["account_kind"] != "mf_folio"
        or row["source_kind"] not in ("cas_cams", "cas_kfintech")
        or row["opening"]
        or row["demat_open"]
    ):
        return False
    if date.fromisoformat(str(row["trade_date"])) != ev.trade_date:
        return False
    if abs(Decimal(str(row["quantity"]))) != abs(ev.quantity):
        return False
    camt = abs(Decimal(str(row["amount"])))
    return abs(camt - abs(ev.amount)) <= Decimal("1.00") or camt == 0 or ev.amount == 0


def _covering_folio_duplicates(
    conn: sqlite3.Connection,
    pan: str,
    instrument_id: int,
    incoming: ParsedAccount,
    ev: ParsedEvent,
    existing_account_id: int | None = None,
) -> list[sqlite3.Row]:
    """Active rows of covering folios that are the same transaction as `ev`.

    A folio number without a suffix and its suffixed folios are separate accounts at import; a
    transaction that appears once under the short number and once under its full number is the
    same transaction (fix122d point 3).
    """
    if incoming.kind != "mf_folio" or _is_opening_only(ev.detail):
        return []
    generic_amcs = {"mutual fund", "unknown", ""}
    incoming_generic = incoming.institution.strip().lower() in generic_amcs
    incoming_amc = _amc_first_token(incoming.institution)
    found: list[sqlite3.Row] = []
    for crow in conn.execute(
        """
        SELECT le.id, le.account_id, le.quantity, le.amount, le.detail,
               a.institution, a.external_id
        FROM ledger_events le
        JOIN accounts a ON a.id = le.account_id
        WHERE a.owner_pan = ? AND a.status = 'active' AND a.kind = 'mf_folio'
          AND le.instrument_id = ? AND le.trade_date = ? AND le.event_type = ?
          AND le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        ORDER BY le.id
        """,
        (pan, instrument_id, ev.trade_date.isoformat(), ev.event_type),
    ):
        if existing_account_id is not None and int(crow["account_id"]) == existing_account_id:
            continue
        if _is_opening_only(_detail_dict(crow["detail"])):
            continue
        cand_generic = str(crow["institution"] or "").strip().lower() in generic_amcs
        cand_amc = _amc_first_token(str(crow["institution"] or ""))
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


def _clean_confirmations(pan_confirmations: Mapping[str, str] | None) -> dict[str, str]:
    confirmations = {
        str(k): str(v).strip().upper()
        for k, v in (pan_confirmations or {}).items()
        if str(v).strip()
    }
    for acc_k, pan_val in confirmations.items():
        if not PAN_FORMAT_RE.match(pan_val):
            raise IngestionError(
                f"Invalid PAN format '{mask_pan(pan_val)}' for {acc_k}. Expected e.g. ABCDE1234F."
            )
    return confirmations


def preview_import(
    conn: sqlite3.Connection,
    raw_bytes: bytes,
    filename: str,
    *,
    password: str | None = None,
    source_kind: str | None = None,
    force_reparse: bool = False,
    pan_confirmations: Mapping[str, str] | None = None,
) -> ImportPreview:
    """Pure read-only preview: classifies +New, =Duplicate, !Conflict and PAN confirmations."""
    confirmations = _clean_confirmations(pan_confirmations)
    if looks_like_exported_ledger_csv(raw_bytes):
        raise IngestionError(LEDGER_CSV_SPREADSHEET_MESSAGE)
    kind_hint = source_kind.strip().lower() if source_kind and source_kind.strip() else None
    if (
        kind_hint == EXPORT_SOURCE_KIND
        or is_export_zip(raw_bytes, filename)
        or (kind_hint is None and filename.lower().endswith(".zip"))
    ):
        archive = parse_ledger_export(raw_bytes)
        return build_export_preview(conn, archive, raw_bytes, filename)
    parsed = detect_and_parse(raw_bytes, filename, password=password, source_kind=source_kind)
    return preview_statement(
        conn,
        parsed,
        hashlib.sha256(raw_bytes).hexdigest(),
        filename,
        force_reparse=force_reparse,
        pan_confirmations=confirmations,
    )


def preview_statement(
    conn: sqlite3.Connection,
    parsed: ParsedStatement,
    file_sha: str,
    filename: str,
    *,
    force_reparse: bool = False,
    pan_confirmations: Mapping[str, str] | None = None,
    ask_depository: bool = True,
) -> ImportPreview:
    """Preview an already parsed statement. Undo replays stored statements through this.

    `ask_depository=False` skips the trial runs that work out depository questions when the file
    has no depository rows; it never changes the answer for a file that has some.
    """
    confirmations = _clean_confirmations(pan_confirmations)
    warnings = list(parsed.warnings)

    existing_file = conn.execute(
        """
        SELECT id, status FROM import_files
        WHERE sha256 = ? AND parser_version = ?
        """,
        (file_sha, parsed.parser_version),
    ).fetchone()
    already_imported = bool(
        existing_file is not None and existing_file["status"] == "committed" and not force_reparse
    )

    acc_by_key = {a.account_key: a for a in parsed.accounts}
    known_pans = [r["pan"] for r in conn.execute("SELECT pan FROM pans")]
    assumed_pan = known_pans[0] if len(known_pans) == 1 else None
    unconfirmed: list[UnconfirmedAccount] = []
    existing_acc_ids: dict[str, int] = {}
    account_identities: dict[str, tuple[str, str, str]] = {}
    effective_pan_by_key: dict[str, str | None] = {}
    secondary_joint_keys: set[str] = set()

    for acc in parsed.accounts:
        row = _resolve_account(conn, acc, confirmations.get(acc.account_key) or acc.detected_pan)[1]
        existing_pan = row["owner_pan"] if row else None
        if row:
            existing_acc_ids[acc.account_key] = int(row["id"])
            account_identities[acc.account_key] = (row["kind"], row["institution"], row["external_id"])
        else:
            account_identities[acc.account_key] = (acc.kind, acc.institution, acc.external_id)

        is_secondary = False
        if acc.holding_pattern == "joint" and existing_pan and acc.detected_pan and existing_pan != acc.detected_pan:
            is_secondary = True
            secondary_joint_keys.add(acc.account_key)

        needs_conf = existing_pan is None or (
            acc.detected_pan is not None and existing_pan != acc.detected_pan and not is_secondary
        )
        if acc.external_id == "ZERODHA-PRIMARY" and row is not None and acc.detected_pan is None:
            needs_conf = True

        effective_pan_by_key[acc.account_key] = (
            existing_pan or confirmations.get(acc.account_key) or acc.detected_pan
        )
        unconfirmed.append(
            UnconfirmedAccount(
                account_key=acc.account_key,
                institution=acc.institution,
                external_id=acc.external_id,
                kind=acc.kind,
                detected_pan=acc.detected_pan,
                existing_pan=existing_pan,
                holding_pattern=acc.holding_pattern,
                needs_confirmation=needs_conf,
                is_secondary_joint_copy=is_secondary,
            )
        )

    if parsed.source_kind == "zerodha_tradebook" and parsed.instruments:
        demat_overlap_names: list[str] = []
        for inst in parsed.instruments.values():
            inst_row = _find_existing_instrument(conn, inst)
            if inst_row is None:
                continue
            has_demat_open = conn.execute(
                """
                SELECT 1 FROM ledger_events le
                WHERE le.instrument_id = ? AND le.event_type = 'OPENING_LOT'
                  AND json_extract(le.detail, '$.demat_opening_balance') = 1
                  AND NOT EXISTS (
                      SELECT 1 FROM ledger_events rev
                      WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
                  )
                LIMIT 1
                """,
                (int(inst_row["id"]),),
            ).fetchone()
            if has_demat_open is not None:
                demat_overlap_names.append(inst.ticker or inst.name)
        if demat_overlap_names:
            sample_names = ", ".join(demat_overlap_names[:5])
            warnings.append(
                f"Existing Demat CAS opening balances found for {sample_names}. "
                "If this Zerodha account and the demat account describe the same holdings, link this import to the demat account; the statement balance adds only the units not already explained at its date."
            )

    diff_events: list[DiffEvent] = []
    incoming_rows: list[IncomingRow] = []
    claimed_detailed_cas_purchases: set[int] = set()
    # With one PAN in the database a file whose owner is not yet confirmed is matched as that PAN's;
    # the commit repeats the matching with the PAN the user confirms.
    dedup_cache: dict[tuple[str, int, str], list[sqlite3.Row]] = {}
    suppressed_cache: dict[tuple[str, int, str], int] = {}
    ignored_list = list_ignored_instruments(conn)
    ignored_ev_counts: dict[str, int] = {}
    ignored_inst_keys: set[str] = set()

    for row_idx, ev in enumerate(parsed.events):
        acc = acc_by_key[ev.account_key]
        inst = parsed.instruments[ev.instrument_key]
        acc_label = f"{acc.institution} · {acc.external_id}"

        if ev.account_key in secondary_joint_keys:
            diff_events.append(
                DiffEvent(
                    status="duplicate",
                    reason="Secondary joint-holder CAS copy (attributed to first holder PAN)",
                    account_key=ev.account_key,
                    account_label=acc_label,
                    instrument_key=ev.instrument_key,
                    instrument_name=inst.name,
                    isin=inst.isin,
                    event_type=ev.event_type,
                    trade_date=ev.trade_date,
                    quantity=ev.quantity,
                    price=ev.price,
                    amount=ev.amount,
                    fees=ev.fees,
                    dedup_key=ev.dedup_key,
                    occurrence_index=ev.occurrence_index,
                    event=ev,
                    row_index=row_idx,
                    conflicting_event_id=None,
                )
            )
            continue

        acc_id = existing_acc_ids.get(ev.account_key)
        eff_pan = effective_pan_by_key.get(ev.account_key)
        status = "new"
        reason = "New transaction"
        conflicting_id: int | None = None
        held_id: int | None = None
        inst_row = _find_existing_instrument(conn, inst)

        ignored_hit = match_ignored_instrument(
            ignored_list,
            existing_instrument_id=int(inst_row["id"]) if inst_row is not None else None,
            isin=inst.isin,
            amfi_code=inst.amfi_code,
            ticker=inst.ticker,
            kind=inst.kind,
        )
        if ignored_hit is not None:
            ignored_inst_keys.add(ev.instrument_key)
            ignored_ev_counts[inst.name] = ignored_ev_counts.get(inst.name, 0) + 1
            diff_events.append(
                DiffEvent(
                    status="duplicate",
                    reason="Ignored instrument (manage in Settings → System & Backups)",
                    account_key=ev.account_key,
                    account_label=acc_label,
                    instrument_key=ev.instrument_key,
                    instrument_name=inst.name,
                    isin=inst.isin,
                    event_type=ev.event_type,
                    trade_date=ev.trade_date,
                    quantity=ev.quantity,
                    price=ev.price,
                    amount=ev.amount,
                    fees=ev.fees,
                    dedup_key=ev.dedup_key,
                    occurrence_index=ev.occurrence_index,
                    event=ev,
                    row_index=row_idx,
                    conflicting_event_id=None,
                )
            )
            continue

        if acc_id is not None:
            ckey = (parsed.source_kind, acc_id, ev.dedup_key)
            if ckey not in dedup_cache:
                dedup_cache[ckey] = _active_events_for_dedup(
                    conn, parsed.source_kind, acc_id, ev.dedup_key
                )
            active_matches = dedup_cache[ckey]
            if ev.occurrence_index < len(active_matches):
                status = "duplicate"
                held_id = int(active_matches[ev.occurrence_index]["id"])
                reason = f"Matches existing ledger event #{held_id}"
            else:
                if ckey not in suppressed_cache:
                    suppressed_cache[ckey] = _user_suppressed_count_for_dedup(
                        conn, parsed.source_kind, acc_id, ev.dedup_key
                    )
                if ev.occurrence_index < len(active_matches) + suppressed_cache[ckey]:
                    status = "duplicate"
                    reason = "Previously deleted or edited by user"

        is_opening_only = bool(
            ev.detail.get("opening_balance_only") or ev.detail.get("demat_opening_balance")
        )
        covering_duplicate = False
        if (
            status == "new"
            and eff_pan
            and inst_row is not None
            and not is_opening_only
        ):
            cover_rows = _covering_folio_duplicates(
                conn,
                eff_pan,
                int(inst_row["id"]),
                acc,
                ev,
                existing_acc_ids.get(ev.account_key),
            )
            if cover_rows:
                crow = cover_rows[0]
                status = "duplicate"
                held_id = int(crow["id"])
                covering_duplicate = True
                reason = (
                    f"Same transaction in covering folio {crow['institution']} · "
                    f"{crow['external_id']} (#{crow['id']})"
                )
        clashing: list[int] = []
        crows: list[sqlite3.Row] = []
        if (
            status == "new"
            and acc_id is not None
            and inst_row is not None
            and not is_opening_only
            and not ev.detail.get("cdsl_depository_txn")
        ):
            srows = _same_day_conflicts(conn, acc_id, int(inst_row["id"]), ev)
            if srows:
                srow = srows[0]
                status = "conflict"
                clashing = [int(r["id"]) for r in srows]
                conflicting_id = int(srow["id"])
                reason = (
                    f"Same-day {ev.event_type} exists (#{srow['id']}: "
                    f"{srow['quantity']} units, ₹{srow['amount']})"
                )

        # Depository rows are settled against broker trades by the settlement rule, not matched
        # row by row here (issue #14).
        if (
            status in ("new", "conflict")
            and eff_pan
            and inst_row is not None
            and not is_opening_only
            and not ev.detail.get("cdsl_depository_txn")
        ):
            crows = _cross_source_conflicts(conn, eff_pan, int(inst_row["id"]), acc_id, ev)
            clashing += [int(r["id"]) for r in crows]
            if crows and status == "new":
                crow = crows[0]
                status = "conflict"
                conflicting_id = int(crow["id"])
                other_lbl = f"{crow['institution']} · {crow['external_id']}"
                reason = (
                    f"Cross-source match in {other_lbl} (#{crow['id']} on {crow['trade_date']}: "
                    f"{crow['quantity']} units, ₹{crow['amount']})"
                )

        default_resolution = None
        if (
            status == "conflict"
            and conflicting_id is not None
            and parsed.source_kind == "zerodha_tradebook"
            and ev.event_type == "BUY"
        ):
            crows_by_id = {int(r["id"]): r for r in crows}
            matching = [
                int(r["id"])
                for r in crows
                if _tradebook_replaces_detailed_cas_folio_purchase(
                    conn,
                    source_kind=parsed.source_kind,
                    ev=ev,
                    existing_event_id=int(r["id"]),
                )
            ]
            unclaimed = [
                cid for cid in matching if cid not in claimed_detailed_cas_purchases
            ]
            if unclaimed:
                chosen = unclaimed[0]
                if chosen != conflicting_id and chosen in crows_by_id:
                    crow = crows_by_id[chosen]
                    conflicting_id = chosen
                    other_lbl = f"{crow['institution']} · {crow['external_id']}"
                    reason = (
                        f"Cross-source match in {other_lbl} (#{crow['id']} on "
                        f"{crow['trade_date']}: {crow['quantity']} units, ₹{crow['amount']})"
                    )
                default_resolution = "replace_existing"
                claimed_detailed_cas_purchases.add(chosen)
            elif matching:
                # More equal tradebook purchases than CAS copies: keep this extra row beside them.
                default_resolution = "keep_both"

        diff_events.append(
            DiffEvent(
                status=status,
                reason=reason,
                account_key=ev.account_key,
                account_label=acc_label,
                instrument_key=ev.instrument_key,
                instrument_name=inst.name,
                isin=inst.isin,
                event_type=ev.event_type,
                trade_date=ev.trade_date,
                quantity=ev.quantity,
                price=ev.price,
                amount=ev.amount,
                fees=ev.fees,
                dedup_key=ev.dedup_key,
                occurrence_index=ev.occurrence_index,
                event=ev,
                row_index=row_idx,
                conflicting_event_id=conflicting_id,
                clashing_event_ids=tuple(clashing),
                held_duplicate=status == "duplicate" and not covering_duplicate,
                held_event_id=held_id,
                default_resolution=default_resolution,
            )
        )
        if status == "new":
            incoming_rows.append(
                IncomingRow(
                    row_index=row_idx,
                    event=ev,
                    pan=eff_pan or assumed_pan,
                    instrument_id=int(inst_row["id"]) if inst_row is not None else None,
                    account_identity=account_identities[ev.account_key],
                    instrument_name=inst.name,
                    isin=inst.isin,
                    instrument_kind=inst.kind,
                )
            )

    filtered_snapshots = []
    ignored_snap_count = 0
    ignored_snap_names: set[str] = set()
    for snap in parsed.snapshots:
        snap_inst = parsed.instruments.get(snap.instrument_key)
        if snap.instrument_key in ignored_inst_keys:
            ignored_snap_count += 1
            if snap_inst:
                ignored_snap_names.add(snap_inst.name)
            continue
        if ignored_list and snap_inst is not None:
            snap_inst_row = _find_existing_instrument(conn, snap_inst)
            if (
                match_ignored_instrument(
                    ignored_list,
                    existing_instrument_id=int(snap_inst_row["id"]) if snap_inst_row is not None else None,
                    isin=snap_inst.isin,
                    amfi_code=snap_inst.amfi_code,
                    ticker=snap_inst.ticker,
                    kind=snap_inst.kind,
                )
                is not None
            ):
                ignored_snap_count += 1
                ignored_snap_names.add(snap_inst.name)
                continue
        filtered_snapshots.append(snap)

    if ignored_ev_counts or ignored_snap_count:
        tot_ev = sum(ignored_ev_counts.values())
        names = sorted(set(ignored_ev_counts.keys()) | ignored_snap_names)
        warnings.append(
            f"Skipped {tot_ev} event(s) and {ignored_snap_count} snapshot(s) for ignored instrument(s): "
            f"{', '.join(names)} (manage in Settings → System & Backups)."
        )

    settled_depository, depository_groups, diff_events = _preview_depository_groups(
        conn,
        parsed=parsed,
        file_sha256=file_sha,
        filename=filename,
        already_imported=already_imported,
        existing_import_id=int(existing_file["id"]) if existing_file else None,
        unconfirmed=unconfirmed,
        diff_events=diff_events,
        snapshots=filtered_snapshots,
        warnings=warnings,
        incoming_rows=incoming_rows,
        effective_pan_by_key=effective_pan_by_key,
        assumed_pan=assumed_pan,
        force_reparse=force_reparse,
        ask_depository=ask_depository,
    )

    safe_diff_events = [
        dataclasses.replace(
            d,
            reason=redact_pans(d.reason),
            instrument_name=redact_pans(d.instrument_name),
            account_label=redact_pans(d.account_label),
        )
        for d in diff_events
    ]
    safe_groups = [
        dataclasses.replace(
            g,
            instrument_name=redact_pans(g.instrument_name),
            reason=redact_pans(g.reason),
        )
        for g in depository_groups
    ]
    safe_settled = [
        dataclasses.replace(
            st,
            reason=redact_pans(st.reason),
            account_label=redact_pans(st.account_label),
        )
        for st in settled_depository
    ]
    return ImportPreview(
        file_sha256=file_sha,
        filename=filename,
        source_kind=parsed.source_kind,
        parser_version=parsed.parser_version,
        already_imported=already_imported,
        existing_import_id=int(existing_file["id"]) if existing_file else None,
        accounts=parsed.accounts,
        instruments=parsed.instruments,
        unconfirmed_accounts=unconfirmed,
        diff_events=safe_diff_events,
        snapshots=filtered_snapshots,
        warnings=[redact_pans(w) for w in warnings],
        settled_depository=safe_settled,
        depository_groups=safe_groups,
    )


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


def _dry_run_import(
    conn: sqlite3.Connection,
    preview_stub: ImportPreview,
    *,
    answer: str,
    pan_confirmations: Mapping[str, str],
    force_reparse: bool,
    pre_live_override: LiveState | None = None,
    snapshot_as_of: date | None = None,
    inspect: Callable[[_RunOutcome], None] | None = None,
) -> _RunOutcome:
    sp = f"chavanni_preview_{answer}"
    conn.execute(f"SAVEPOINT {sp}")
    try:
        outcome = _import_transaction(
            conn,
            preview_stub,
            now=datetime.now(UTC).isoformat(),
            pan_confirmations=pan_confirmations,
            include_conflicts=False,
            resolutions={},
            group_answers={},
            account_overrides={},
            force_reparse=force_reparse,
            dry_run=True,
            dry_run_answer=answer,
            pre_live_override=pre_live_override,
            snapshot_as_of=snapshot_as_of,
        )
        if inspect is not None:
            inspect(outcome)
    except BaseException:
        conn.execute(f"ROLLBACK TO {sp}")
        conn.execute(f"RELEASE {sp}")
        raise
    else:
        conn.execute(f"ROLLBACK TO {sp}")
        conn.execute(f"RELEASE {sp}")
        return outcome


def _delta_words(change: Decimal) -> str:
    if change > Decimal("0"):
        return f"adds {qty_text(change)} units"
    if change < Decimal("0"):
        return f"removes {qty_text(abs(change))} units"
    return "leaves holdings unchanged"


def _change_sentence(add: Decimal, skip: Decimal) -> str:
    if add == skip:
        if add == Decimal("0"):
            return "Holdings unchanged."
        return f"The holding {_delta_words(add)}."
    return (
        f"If added, the holding {_delta_words(add)}; "
        f"if skipped, the holding {_delta_words(skip)}."
    )


def _statement_note(units: Decimal, explained: Decimal) -> str:
    return (
        f"Statement says {qty_text(units)} units, {qty_text(explained)} already in your records."
    )


def _outcome_row_state(
    outcome: _RunOutcome, row_index: int
) -> tuple[Decimal, Decimal, str] | None:
    if outcome.captured is None:
        return None
    live = outcome.captured.live
    eid = outcome.inserted_event_ids.get(row_index)
    if eid is None:
        return None
    ev = live.events_by_id.get(eid)
    if ev is None:
        return None
    match = live.matches.get(eid)
    settled = match.settled if match is not None else Decimal("0")
    remainder = max(Decimal("0"), abs(ev.quantity) - settled)
    allocs = match.allocations if match is not None else ()
    return settled, remainder, trade_text(allocs, live.events_by_id, live.labels)


def _preview_depository_groups(
    conn: sqlite3.Connection,
    *,
    parsed: ParsedStatement,
    file_sha256: str,
    filename: str,
    already_imported: bool,
    existing_import_id: int | None,
    unconfirmed: list[UnconfirmedAccount],
    diff_events: list[DiffEvent],
    snapshots: list[ParsedSnapshot],
    warnings: list[str],
    incoming_rows: list[IncomingRow],
    effective_pan_by_key: Mapping[str, str | None],
    assumed_pan: str | None,
    force_reparse: bool,
    ask_depository: bool = True,
) -> tuple[list[SettledDepositoryRow], list[DepositoryGroupPreview], list[DiffEvent]]:
    """Run the real import transaction (add, then skip) inside savepoints and roll back."""
    if not ask_depository and not any(_is_depository_event(r.event) for r in incoming_rows):
        return [], [], list(diff_events)
    stub = ImportPreview(
        file_sha256=file_sha256,
        filename=filename,
        source_kind=parsed.source_kind,
        parser_version=parsed.parser_version,
        already_imported=already_imported,
        existing_import_id=existing_import_id,
        accounts=parsed.accounts,
        instruments=parsed.instruments,
        unconfirmed_accounts=unconfirmed,
        diff_events=list(diff_events),
        snapshots=list(snapshots),
        warnings=list(warnings),
        settled_depository=[],
        depository_groups=[],
    )
    as_of = today_ist()
    potential: dict[str, tuple[str, int | None]] = {}
    for row in incoming_rows:
        ev = row.event
        if not _is_depository_event(ev) or not row.pan:
            continue
        gkey = f"{row.pan}:{ev.instrument_key}"
        if gkey not in potential:
            inst = parsed.instruments.get(ev.instrument_key)
            existing = _find_existing_instrument(conn, inst) if inst is not None else None
            potential[gkey] = (
                row.pan,
                int(existing["id"]) if existing is not None else None,
            )
    relevant_ids = {
        int(row.instrument_id)
        for row in incoming_rows
        if row.instrument_id is not None
    } | {int(iid) for _pan, iid in potential.values() if iid is not None}
    dry_confirmations: dict[str, str] = {}
    for acc in parsed.accounts:
        pan = effective_pan_by_key.get(acc.account_key) or assumed_pan
        if pan:
            dry_confirmations[acc.account_key] = str(pan).upper()

    started = not conn.in_transaction
    if started:
        conn.execute("BEGIN IMMEDIATE")
    try:
        from chavanni.core.ledger.engine import load_ledger, replay_lots

        existing_ids = set(relevant_ids)
        for inst in parsed.instruments.values():
            row = _find_existing_instrument(conn, inst)
            if row is not None:
                existing_ids.add(int(row["id"]))
        before_ledger = (
            load_ledger(conn, as_of=as_of, instrument_ids=sorted(existing_ids))
            if existing_ids and not already_imported
            else None
        )
        after_capture: dict[str, tuple[object | None, dict[int, int]]] = {}

        def _capture_after(kind: str) -> Callable[[_RunOutcome], None]:
            def capture(out: _RunOutcome) -> None:
                ids = set(existing_ids)
                for inst in parsed.instruments.values():
                    row = _find_existing_instrument(conn, inst)
                    if row is not None:
                        ids.add(int(row["id"]))
                after_ledger = (
                    load_ledger(conn, as_of=as_of, instrument_ids=sorted(ids)) if ids else None
                )
                new_rows: dict[int, int] = {}
                file_id = out.result.import_file_id
                for r in conn.execute(
                    "SELECT id, origin FROM ledger_events WHERE import_file_id = ? "
                    "AND event_type = 'OPENING_LOT'",
                    (file_id,),
                ):
                    origin_text = str(r["origin"] or "")
                    if origin_text.startswith("c") and ":" in origin_text:
                        try:
                            new_rows[int(origin_text.split(":", 1)[1])] = int(r["id"])
                        except ValueError:
                            pass
                after_capture[kind] = (after_ledger, new_rows)

            return capture

        baseline_live: LiveState | None = None
        baseline_snapshots: dict[str, GroupSnapshot] = {}
        if potential:
            baseline = capture_state(conn, potential, sorted(relevant_ids), as_of=as_of)
            baseline_live = baseline.live
            baseline_snapshots = baseline.snapshots
        add_out = _dry_run_import(
            conn,
            stub,
            answer="add",
            pan_confirmations=dry_confirmations,
            force_reparse=force_reparse,
            pre_live_override=baseline_live,
            snapshot_as_of=as_of,
            inspect=_capture_after("add"),
        )
        if potential or add_out.groups:
            skip_out = _dry_run_import(
                conn,
                stub,
                answer="skip",
                pan_confirmations=dry_confirmations,
                force_reparse=force_reparse,
                pre_live_override=baseline_live,
                snapshot_as_of=as_of,
                inspect=_capture_after("skip"),
            )
        else:
            skip_out = add_out

        groups_by_key: dict[str, DepositoryGroupPreview] = {}
        row_group: dict[int, str] = {}
        add_live = add_out.captured.live if add_out.captured is not None else None
        skip_live = skip_out.captured.live if skip_out.captured is not None else None
        _ = skip_live
        for gkey, ginfo in add_out.groups.items():
            base_snap = baseline_snapshots.get(gkey, GroupSnapshot())
            add_snap = add_out.snapshots.get(gkey, GroupSnapshot())
            skip_ginfo = skip_out.groups.get(gkey)
            skip_snap = skip_out.snapshots.get(gkey, add_snap if not skip_ginfo else GroupSnapshot())
            settled_identities: set[tuple[object, ...]] = set()
            has_unsettled_incoming = False
            if add_live is not None:
                for ridx in ginfo.row_indices:
                    eid = add_out.inserted_event_ids.get(ridx)
                    if eid is None:
                        has_unsettled_incoming = True
                        continue
                    ev = add_live.events_by_id.get(eid)
                    if ev is None or not is_depository_row(ev):
                        continue
                    match = add_live.matches.get(eid)
                    settled_qty = match.settled if match is not None else Decimal("0")
                    if settled_qty < abs(ev.quantity):
                        # Partial and unmatched incoming rows stay in the snapshot comparison:
                        # they must produce a question even when a credit and a debit cancel.
                        has_unsettled_incoming = True
                        continue
                    acc = add_live.accounts.get(ev.account_id)
                    if acc is not None:
                        settled_identities.add(depository_event_identity(ev, acc))
            effective_add = snapshot_without_rows(add_snap, settled_identities)
            needs_question = bool(ginfo.has_broker_trades) and (
                has_unsettled_incoming or effective_add != base_snap
            )
            if needs_question and add_snap == skip_snap:
                needs_question = False
            add_change = add_snap.units - base_snap.units
            skip_change = skip_snap.units - base_snap.units
            all_indices = tuple(sorted(ginfo.row_indices))
            skip_ids = (
                tuple(sorted(skip_ginfo.kept_row_indices))
                if skip_ginfo is not None
                else all_indices
            )
            dep_rows = [r for r in incoming_rows if r.row_index in set(all_indices)]
            if needs_question:
                dropped = [r for r in dep_rows if r.row_index not in set(skip_ids)]
                qkind = group_question_kind(dep_rows, dropped)
                base_reason = group_reason(ginfo.instrument_name, qkind, add_change - skip_change)
                reason = f"{base_reason} {_change_sentence(add_change, skip_change)}"
            else:
                qkind = None
                # A group without a question always stores all its rows.
                skip_ids = all_indices
                skip_snap = add_snap
                skip_change = add_change
                reason = (
                    f"This file leaves holdings unchanged for {ginfo.instrument_name}."
                    if add_change == Decimal("0")
                    else f"This file {_delta_words(add_change)} of {ginfo.instrument_name}."
                )
            groups_by_key[gkey] = DepositoryGroupPreview(
                group_key=gkey,
                pan=ginfo.pan,
                instrument_key=ginfo.instrument_key,
                instrument_name=ginfo.instrument_name,
                isin=ginfo.isin,
                row_indices=all_indices,
                add_units=add_change,
                skip_units=skip_change,
                skip_row_indices=skip_ids,
                question_kind=qkind,
                reason=reason,
                has_broker_trades=ginfo.has_broker_trades,
                add_snapshot=add_snap,
                skip_snapshot=skip_snap,
            )
            for ridx in all_indices:
                row_group[ridx] = gkey

        updated_diffs = list(diff_events)
        for idx, d in enumerate(updated_diffs):
            if d.status != "new":
                continue
            gkey = row_group.get(d.row_index)
            if gkey is None:
                continue
            ginfo = add_out.groups[gkey]
            group_preview = groups_by_key[gkey]
            if not ginfo.has_broker_trades:
                updated_diffs[idx] = dataclasses.replace(
                    d,
                    reason=(
                        f"New transaction. {_change_sentence(group_preview.add_units, group_preview.skip_units)}"
                    ),
                )
                continue
            skip_state = None
            if d.row_index in set(group_preview.skip_row_indices):
                skip_state = _outcome_row_state(skip_out, d.row_index) or _outcome_row_state(
                    add_out, d.row_index
                )
            full_skip = (
                skip_state is not None
                and skip_state[1] <= Decimal("0")
                and skip_state[0] >= abs(d.quantity)
            )
            if d.row_index in set(group_preview.skip_row_indices) and full_skip:
                _settled, remainder, alloc_text = skip_state
                row_reason = (
                    f"Settles existing broker trades: {alloc_text}. "
                    f"{_change_sentence(group_preview.add_units, group_preview.skip_units)}"
                )
                settled_qty = max(Decimal("0"), abs(d.quantity) - remainder)
                updated_diffs[idx] = dataclasses.replace(
                    d,
                    status="settles",
                    reason=row_reason,
                    settled_quantity=settled_qty,
                    question_kind=None,
                    group_key=gkey,
                )
            else:
                add_state = _outcome_row_state(add_out, d.row_index)
                if add_state is not None:
                    _settled, add_remainder, _alloc = add_state
                    settled_qty = max(Decimal("0"), abs(d.quantity) - add_remainder)
                else:
                    settled_qty = Decimal("0")
                updated_diff = dataclasses.replace(
                    d,
                    status="question",
                    reason=group_preview.reason,
                    settled_quantity=settled_qty,
                    question_kind=group_preview.question_kind or QUESTION_CREDIT,
                    group_key=gkey,
                )
                updated_diffs[idx] = updated_diff

        # Preview changes: holdings after minus holdings before from the same replay, plus the
        # statement balances whose counted units change. The dry runs above already hold the
        # committed state inside their savepoints.
        if not already_imported and "add" in after_capture:
            add_ledger, add_new_rows = after_capture["add"]
            skip_ledger, skip_new_rows = after_capture.get("skip", after_capture["add"])

            def _opening_map(ledger_obj) -> dict[int, object]:
                if ledger_obj is None:
                    return {}
                return {
                    ev.id: ev
                    for ev in ledger_obj.events
                    if ev.event_type == "OPENING_LOT" and ev.statement_units is not None
                }

            def _opening_lines(ledger_obj, new_rows: dict[int, int]):
                if ledger_obj is None:
                    return []
                before_open = _opening_map(before_ledger)
                after_open = _opening_map(ledger_obj)
                lines: list[tuple[int | None, str, str, Decimal]] = []
                for eid, ev in after_open.items():
                    acc = ledger_obj.accounts.get(ev.account_id)
                    inst_obj = ledger_obj.instruments.get(ev.instrument_id)
                    label = f"{acc.institution} · {acc.external_id}" if acc else "account"
                    name = inst_obj.name if inst_obj else "holding"
                    q = ev.statement_units or ZERO_DEC
                    explained = ev.statement_explained or ZERO_DEC
                    added = abs(ev.quantity)
                    old_ev = before_open.get(eid)
                    row_index = next((ri for ri, nid in new_rows.items() if nid == eid), None)
                    if old_ev is not None:
                        old_added = abs(old_ev.quantity)
                        if old_added != added:
                            removed = old_added - added
                            if removed > 0:
                                line = (
                                    f"Opening balance in {label} for {name} on {ev.trade_date.isoformat()}: "
                                    f"removes {qty_text(removed)} units from the balance counted "
                                    f"({_statement_note(q, explained)} It now adds {qty_text(added)} units.)"
                                )
                                lines.append((None, line, "lowered", removed))
                            else:
                                line = (
                                    f"Opening balance in {label} for {name} on {ev.trade_date.isoformat()}: "
                                    f"adds {qty_text(-removed)} more units ({_statement_note(q, explained)} "
                                    f"It now adds {qty_text(added)} units.)"
                                )
                                lines.append((None, line, "raised", -removed))
                    else:
                        if added <= ZERO_DEC:
                            if explained > 0:
                                line = (
                                    f"Opening balance in {label} for {name} on {ev.trade_date.isoformat()}: "
                                    f"{_statement_note(q, explained)} Already counted."
                                )
                            else:
                                line = (
                                    f"Opening balance in {label} for {name} on {ev.trade_date.isoformat()}: "
                                    f"already counted."
                                )
                        elif explained > 0:
                            line = (
                                f"Opening balance in {label} for {name} on {ev.trade_date.isoformat()}: "
                                f"{_statement_note(q, explained)} Adds {qty_text(added)} units."
                            )
                        else:
                            line = (
                                f"Opening balance in {label} for {name} on {ev.trade_date.isoformat()}: "
                                f"adds {qty_text(added)} units."
                            )
                        lines.append((row_index, line, "added" if added > ZERO_DEC else "unchanged", added))
                return lines

            def _opening_warning_lines(lines) -> list[str]:
                if len(lines) <= 5:
                    return [line for _, line, _, _ in lines]
                added_n = sum(1 for _, _, kind, _ in lines if kind == "added")
                lowered_n = sum(1 for _, _, kind, _ in lines if kind == "lowered")
                raised_n = sum(1 for _, _, kind, _ in lines if kind == "raised")
                unchanged_n = sum(1 for _, _, kind, _ in lines if kind == "unchanged")
                parts: list[str] = []
                if added_n:
                    parts.append(f"{added_n} added")
                if lowered_n:
                    parts.append(f"{lowered_n} lowered")
                if raised_n:
                    parts.append(f"{raised_n} raised")
                if unchanged_n:
                    parts.append(f"{unchanged_n} unchanged")
                return [f"Opening balances: {', '.join(parts)}."]

            add_lines = _opening_lines(add_ledger, add_new_rows)
            skip_lines = (
                _opening_lines(skip_ledger, skip_new_rows)
                if skip_ledger is not add_ledger
                else add_lines
            )
            for row_index, line, _kind, _units in add_lines:
                if row_index is not None:
                    for idx, d in enumerate(updated_diffs):
                        if d.row_index == row_index:
                            ev_obj = after_capture["add"][0]
                            after_ev = None
                            if ev_obj is not None:
                                for candidate in ev_obj.events:
                                    if candidate.id == add_new_rows.get(row_index):
                                        after_ev = candidate
                                        break
                            if after_ev is not None:
                                added_units = abs(after_ev.quantity)
                                display_amt = statement_display_amount(
                                    after_ev.statement_units, added_units, after_ev.amount
                                )
                                updated_diffs[idx] = dataclasses.replace(
                                    d,
                                    quantity=added_units,
                                    amount=display_amt,
                                    reason=line,
                                    statement_units=after_ev.statement_units,
                                    statement_explained=after_ev.statement_explained,
                                )
                            break

            def _unit_map(ledger_obj) -> dict[tuple[str | None, int], Decimal]:
                if ledger_obj is None:
                    return {}
                rep = replay_lots(ledger_obj)
                out: dict[tuple[str | None, int], Decimal] = defaultdict(lambda: ZERO_DEC)
                for (aid, iid), value in rep.units_by_acc_inst.items():
                    acc = ledger_obj.accounts.get(aid)
                    out[(acc.owner_pan if acc else None, iid)] += value
                return out

            before_units = _unit_map(before_ledger)
            add_units = _unit_map(add_ledger)
            skip_units = _unit_map(skip_ledger)
            keys = set(before_units) | set(add_units) | set(skip_units)
            if skip_ledger is not add_ledger and skip_lines != add_lines:
                warnings.extend(f"If added: {line}" for line in _opening_warning_lines(add_lines))
                warnings.extend(f"If skipped: {line}" for line in _opening_warning_lines(skip_lines))
            else:
                warnings.extend(_opening_warning_lines(add_lines))
            affected: list[tuple[str, Decimal, Decimal]] = []
            for k in sorted(keys, key=lambda x: (x[0] or "", x[1])):
                d_add = add_units.get(k, ZERO_DEC) - before_units.get(k, ZERO_DEC)
                d_skip = skip_units.get(k, ZERO_DEC) - before_units.get(k, ZERO_DEC)
                if d_add == 0 and d_skip == 0:
                    continue
                name = "holding"
                any_ledger = add_ledger or skip_ledger
                if any_ledger is not None and k[1] in any_ledger.instruments:
                    name = any_ledger.instruments[k[1]].name
                affected.append((name, d_add, d_skip))
            if len(affected) <= 5:
                for name, d_add, d_skip in affected:
                    if d_add == d_skip:
                        if d_add == ZERO_DEC:
                            warnings.append(f"Holdings unchanged for {name}.")
                        else:
                            warnings.append(f"Holdings for {name}: {_delta_words(d_add)}.")
                    else:
                        warnings.append(
                            f"Holdings for {name}: if added, {_delta_words(d_add)}; "
                            f"if skipped, {_delta_words(d_skip)}."
                        )
            else:
                def _counts(ds: list[Decimal]) -> str:
                    pos = sum(1 for d in ds if d > 0)
                    neg = sum(1 for d in ds if d < 0)
                    zero = sum(1 for d in ds if d == 0)
                    bits = []
                    if pos:
                        bits.append(f"{pos} add units")
                    if neg:
                        bits.append(f"{neg} remove units")
                    if zero:
                        bits.append(f"{zero} unchanged")
                    return ", ".join(bits)

                if all(a == s for _, a, s in affected):
                    warnings.append(
                        f"Holdings change: {_counts([a for _, a, _ in affected])}."
                    )
                else:
                    warnings.append(
                        "Holdings change: if added, "
                        f"{_counts([a for _, a, _ in affected])}; if skipped, "
                        f"{_counts([s for _, _, s in affected])}."
                    )
            before_messages = (
                set(statement_bonus_preview_messages(before_ledger))
                if before_ledger is not None
                else set()
            )
            if add_ledger is not None:
                for text in statement_bonus_preview_messages(add_ledger):
                    if text not in before_messages:
                        warnings.append(text)

        settled_stored = [
            SettledDepositoryRow(
                event_id=st.event.id,
                account_label=st.account_label,
                event_type=st.event.event_type,
                trade_date=st.event.trade_date,
                quantity=abs(st.event.quantity),
                settled_quantity=st.settled,
                remainder=st.remainder,
                reason=st.reason,
            )
            for st in add_out.stored_settlements
        ]
        return settled_stored, list(groups_by_key.values()), updated_diffs
    finally:
        if started:
            conn.execute("ROLLBACK")


def preview_import_with_auto_unlock(
    conn: sqlite3.Connection,
    config: Config,
    raw_bytes: bytes,
    filename: str,
    *,
    password: str | None = None,
    source_kind: str | None = None,
    force_reparse: bool = False,
    pan_confirmations: Mapping[str, str] | None = None,
) -> ImportPreview:
    """Run preview_import, automatically trying saved cas_password* secrets on PasswordRequiredError."""
    try:
        return preview_import(
            conn,
            raw_bytes,
            filename,
            password=password,
            source_kind=source_kind,
            force_reparse=force_reparse,
            pan_confirmations=pan_confirmations,
        )
    except PasswordRequiredError as first_exc:
        if password or not (filename.lower().endswith(".pdf") or raw_bytes.lstrip()[:5] == b"%PDF-"):
            raise
        secret_names = [n for n in list_secret_names(conn) if n.startswith("cas_password")]
        for sname in secret_names:
            try:
                cand_pw = get_secret(conn, config, sname)
            except Exception:
                cand_pw = None
            if not cand_pw:
                continue
            try:
                prev_unlocked = preview_import(
                    conn,
                    raw_bytes,
                    filename,
                    password=cand_pw,
                    source_kind=source_kind,
                    force_reparse=force_reparse,
                    pan_confirmations=pan_confirmations,
                )
                prev_unlocked.warnings.append(f"Unlocked using saved secret '{sname}'.")
                return prev_unlocked
            except PasswordRequiredError:
                continue
        raise first_exc


def _upsert_pan(conn: sqlite3.Connection, pan: str, now: str) -> None:
    existing = conn.execute("SELECT pan FROM pans WHERE pan = ?", (pan,)).fetchone()
    if existing is None:
        is_first = conn.execute("SELECT count(*) FROM pans").fetchone()[0] == 0
        label = "Primary" if is_first else f"Member {pan[-4:]}"
        conn.execute(
            "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, ?, ?, ?)",
            (pan, label, 1 if is_first else 0, now),
        )


def _resolve_account(
    conn: sqlite3.Connection, acc: ParsedAccount, confirmed_pan: str | None
) -> tuple[ParsedAccount, sqlite3.Row | None]:
    """The account a statement account is filed under, and its row if it exists yet.

    The one place that chooses: the preview shows the rows of this account and the commit
    writes to it. A Zerodha file with no PAN of its own whose name is already held by another
    PAN goes to an account of its own (`ZERODHA-<last 4 of the PAN>`).
    """
    row = _find_existing_account(conn, acc)
    if (
        row is not None
        and acc.external_id == "ZERODHA-PRIMARY"
        and confirmed_pan
        and row["owner_pan"]
        and row["owner_pan"] != confirmed_pan
    ):
        disambig_ext = f"ZERODHA-{confirmed_pan[-4:]}"
        return _resolve_account(
            conn,
            ParsedAccount(
                account_key=f"demat:Zerodha:{disambig_ext}",
                kind=acc.kind,
                institution=acc.institution,
                external_id=disambig_ext,
                detected_pan=confirmed_pan,
                holding_pattern=acc.holding_pattern,
                holder_names=acc.holder_names,
                coverage_start=acc.coverage_start,
                coverage_end=acc.coverage_end,
            ),
            confirmed_pan,
        )
    return acc, row


def _upsert_account(
    conn: sqlite3.Connection,
    acc: ParsedAccount,
    confirmed_pan: str | None,
    now: str,
) -> int:
    acc, row = _resolve_account(conn, acc, confirmed_pan)
    if row is not None:
        acc_id = int(row["id"])
        if acc.kind == "mf_folio":
            old_parts = folio_parts(str(row["external_id"] or ""))
            new_parts = folio_parts(acc.external_id)
            new_ext = str(row["external_id"] or "")
            if old_parts is not None and old_parts == new_parts:
                new_ext = new_parts[0] + (f"/{new_parts[1]}" if new_parts[1] else "")
            new_inst = _preferred_institution(str(row["institution"] or ""), acc.institution)
            if new_ext != row["external_id"] or new_inst != row["institution"]:
                conn.execute(
                    "UPDATE accounts SET external_id = ?, institution = ? WHERE id = ?",
                    (new_ext, new_inst, acc_id),
                )
        if confirmed_pan and row["owner_pan"] is None:
            conn.execute(
                "UPDATE accounts SET owner_pan = ?, owner_confirmed_at = ? WHERE id = ?",
                (confirmed_pan, now, acc_id),
            )
        return acc_id

    cur = conn.execute(
        """
        INSERT INTO accounts (
            kind, institution, external_id, owner_pan, holding_pattern,
            owner_confirmed_at, status, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, 'active', ?)
        """,
        (
            acc.kind,
            acc.institution,
            acc.external_id,
            confirmed_pan,
            acc.holding_pattern,
            now if confirmed_pan else None,
            now,
        ),
    )
    return int(cur.lastrowid)


def _upsert_instrument(conn: sqlite3.Connection, inst: ParsedInstrument) -> int:
    row = _find_existing_instrument(conn, inst)
    if row is not None:
        return int(row["id"])
    cur = conn.execute(
        """
        INSERT INTO instruments (
            kind, isin, amfi_code, ticker, exchange, name, amc,
            category, sub_category, plan_type, option_type, currency
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            inst.kind,
            inst.isin,
            inst.amfi_code,
            inst.ticker,
            inst.exchange,
            inst.name,
            inst.amc,
            inst.category,
            inst.sub_category,
            inst.plan_type,
            inst.option_type,
            inst.currency,
        ),
    )
    return int(cur.lastrowid)


def _ledger_id_floor(existing_imp: sqlite3.Row | None, ledger_end: int) -> int:
    """Last ledger id before the current commit of a file."""
    if existing_imp is not None and existing_imp["status"] == "committed":
        return int(json.loads(existing_imp["summary"])["ledger_id_floor"])
    return ledger_end


def _import_event_values(ev: ParsedEvent, detail: Mapping[str, object]) -> dict[str, object]:
    return {
        "event_type": ev.event_type,
        "trade_date": ev.trade_date.isoformat(),
        "settle_date": ev.settle_date.isoformat() if ev.settle_date else None,
        "quantity": str(ev.quantity),
        "price": str(ev.price),
        "amount": str(ev.amount),
        "fees": str(ev.fees),
        "currency": ev.currency,
        "detail": dict(detail),
    }


def _append_import_event(
    conn: sqlite3.Connection,
    import_file_id: int,
    source_kind: str,
    account_id: int,
    instrument_id: int,
    dedup_key: str,
    occurrence_index: int,
    values: dict[str, object],
    now: str,
    origin: str | None,
) -> int:
    while conn.execute(
        """
        SELECT 1 FROM ledger_events
        WHERE source_kind = ? AND account_id = ? AND dedup_key = ? AND occurrence_index = ?
        """,
        (source_kind, account_id, dedup_key, occurrence_index),
    ).fetchone() is not None:
        occurrence_index += 1
    cur = conn.execute(
        """
        INSERT INTO ledger_events (
            event_type, account_id, instrument_id, trade_date, settle_date,
            quantity, price, amount, fees, currency, source_kind,
            import_file_id, dedup_key, occurrence_index, detail, created_at, origin
        ) VALUES (
            :event_type, :account_id, :instrument_id, :trade_date, :settle_date,
            :quantity, :price, :amount, :fees, :currency, :source_kind,
            :import_file_id, :dedup_key, :occurrence_index, :detail, :created_at, :origin
        )
        """,
        {
            **values,
            "account_id": account_id,
            "instrument_id": instrument_id,
            "source_kind": source_kind,
            "import_file_id": import_file_id,
            "dedup_key": dedup_key,
            "occurrence_index": occurrence_index,
            "detail": json.dumps(values["detail"]),
            "created_at": now,
            "origin": origin,
        },
    )
    return int(cur.lastrowid)


def _append_reversal_for_event(
    conn: sqlite3.Connection,
    target_event_id: int,
    import_file_id: int,
    now: str,
    extra_detail: Mapping[str, object] | None = None,
) -> bool:
    """Reverse an older event on behalf of `import_file_id`; False if it was already reversed."""
    already_rev = conn.execute(
        "SELECT 1 FROM ledger_events WHERE event_type = 'REVERSAL' AND related_event_id = ? LIMIT 1",
        (target_event_id,),
    ).fetchone()
    if already_rev is not None:
        return False
    r = conn.execute("SELECT * FROM ledger_events WHERE id = ?", (target_event_id,)).fetchone()
    if r is None:
        raise IngestionError(f"Conflicting event #{target_event_id} does not exist.")
    dkey = hashlib.sha256(f"REVERSAL|{r['id']}|REPLACE|{import_file_id}".encode()).hexdigest()[:32]
    conn.execute(
        """
        INSERT INTO ledger_events (
            event_type, account_id, instrument_id, trade_date, settle_date,
            quantity, price, amount, fees, currency, related_event_id,
            source_kind, import_file_id, dedup_key, occurrence_index, detail, created_at
        ) VALUES ('REVERSAL', ?, ?, ?, ?, ?, ?, ?, '0', ?, ?, 'reversal', ?, ?, 0, ?, ?)
        """,
        (
            r["account_id"],
            r["instrument_id"],
            r["trade_date"],
            r["settle_date"],
            r["quantity"],
            r["price"],
            r["amount"],
            r["currency"],
            r["id"],
            import_file_id,
            dkey,
            json.dumps(
                {
                    "reversed_event_id": r["id"],
                    "replaced_by_import_file_id": import_file_id,
                    **(extra_detail or {}),
                }
            ),
            now,
        ),
    )
    return True


def commit_import(
    conn: sqlite3.Connection,
    config: Config,
    preview: ImportPreview,
    raw_bytes: bytes,
    *,
    pan_confirmations: Mapping[str, str] | None = None,
    include_conflicts: bool = False,
    conflict_resolutions: Mapping[int, str] | None = None,
    depository_answers: Mapping[str, str] | None = None,
    account_overrides: Mapping[str, int] | None = None,
    force_reparse: bool = False,
) -> ImportResult:
    """Atomically commit a previewed import in one BEGIN IMMEDIATE transaction."""
    if preview.export_archive is not None:
        return commit_ledger_export(conn, preview, preview.export_archive)
    if preview.already_imported and preview.existing_import_id is not None:
        return ImportResult(
            import_file_id=preview.existing_import_id,
            file_sha256=preview.file_sha256,
            already_imported=True,
            inserted_events=0,
            skipped_duplicates=preview.duplicate_count,
            inserted_snapshots=0,
            warnings=preview.warnings,
        )

    resolutions: dict[int, str] = {}
    for raw_idx, raw_act in (conflict_resolutions or {}).items():
        act = str(raw_act).strip().lower()
        if act not in VALID_CONFLICT_RESOLUTIONS and act not in VALID_QUESTION_ANSWERS:
            raise IngestionError(f"Unsupported conflict resolution '{raw_act}'.")
        resolutions[int(raw_idx)] = act

    group_answers: dict[str, str] = {}
    for raw_key, raw_act in (depository_answers or {}).items():
        act = str(raw_act).strip().lower()
        if act not in VALID_QUESTION_ANSWERS:
            raise IngestionError(f"Unsupported depository answer '{raw_act}'.")
        group_answers[str(raw_key)] = act

    # Row-index answers from the older single-resolution API still map onto their group.
    for raw_idx, act in resolutions.items():
        if act not in VALID_QUESTION_ANSWERS:
            continue
        idx = int(raw_idx)
        for pg in preview.depository_groups:
            if idx in pg.row_indices:
                group_answers.setdefault(pg.group_key, act)
                break

    missing_answers = [
        pg.group_key
        for pg in preview.depository_groups
        if pg.question_kind is not None and pg.group_key not in group_answers
    ]
    if missing_answers:
        raise IngestionError(
            f"{len(missing_answers)} depository group(s) need an answer: unmatched rows are not "
            "settled by broker trades, so choose to add or skip each group. "
            "Preview the file again to see them."
        )

    overrides: dict[str, int] = {}
    for acc_k, target_id in (account_overrides or {}).items():
        if target_id is None:
            continue
        tid = int(target_id)
        row = conn.execute(
            "SELECT id FROM accounts WHERE id = ? AND status = 'active'", (tid,)
        ).fetchone()
        if row is None:
            raise IngestionError(f"Invalid account override id {tid} for {acc_k}.")
        overrides[acc_k] = tid

    confirmations = {k: v.strip().upper() for k, v in (pan_confirmations or {}).items() if v.strip()}
    for acc_k, pan_val in confirmations.items():
        if not PAN_FORMAT_RE.match(pan_val):
            raise IngestionError(
                f"Invalid PAN format '{mask_pan(pan_val)}' for {acc_k}. Expected e.g. ABCDE1234F."
            )

    for u in preview.unconfirmed_accounts:
        if u.account_key in overrides or u.is_secondary_joint_copy:
            continue
        if not u.needs_confirmation:
            continue
        if confirmations.get(u.account_key):
            continue
        if u.external_id == "ZERODHA-PRIMARY" and u.detected_pan is None:
            raise IngestionError(
                f"PAN confirmation required for {u.institution} · {u.external_id}."
            )
        if not u.detected_pan and not u.existing_pan:
            raise IngestionError(
                f"PAN confirmation required for {u.institution} · {u.external_id}."
            )

    now = datetime.now(UTC).isoformat()
    with write_tx(conn):
        outcome = _import_transaction(
            conn,
            preview,
            now=now,
            pan_confirmations=confirmations,
            include_conflicts=include_conflicts,
            resolutions=resolutions,
            group_answers=group_answers,
            account_overrides=overrides,
            force_reparse=force_reparse,
        )

    config.ensure_dirs()
    raw_dest = config.imports_dir / preview.file_sha256
    if not raw_dest.exists():
        raw_dest.write_bytes(raw_bytes)

    return outcome.result


def _import_transaction(
    conn: sqlite3.Connection,
    preview: ImportPreview,
    *,
    now: str,
    pan_confirmations: Mapping[str, str],
    include_conflicts: bool,
    resolutions: Mapping[int, str],
    group_answers: Mapping[str, str],
    account_overrides: Mapping[str, int],
    force_reparse: bool,
    dry_run: bool = False,
    dry_run_answer: str | None = None,
    pre_live_override: LiveState | None = None,
    snapshot_as_of: date | None = None,
    record: bool = True,
    asked: frozenset[str] | None = None,
    capture_live: bool = True,
    origin_of: Callable[[int], str] | None = None,
) -> _RunOutcome:
    """Write one import inside the caller's transaction and run group snapshot validation.

    A real commit (`record`) also stores what it contained, so undo can replay it. Undo replays
    with `record=False`. `asked` names the depository groups the user answered; `None` means
    the groups the preview asked about. An "add" is marked `user_added` only for those, so a
    group that was never asked keeps its rows as they were first imported. `capture_live=False`
    (undo) skips loading and matching the live rows when the file has no depository rows, since
    only the depository questions and the settled-rows count use them. Every row written gets its
    origin from `origin_of(row_index)`: a real commit's rows are `c<number of the commit it saves>:<row>`;
    an undo gives the origin each row had in the commit it replays.
    """
    commit_seq = next_seq(conn, "import_commits")
    if origin_of is None and record:
        origin_of = partial("c{}:{}".format, commit_seq)
    inserted_events = 0
    skipped_dups = preview.duplicate_count
    inserted_snaps = 0
    secondary_joint_keys = {
        u.account_key for u in preview.unconfirmed_accounts if u.is_secondary_joint_copy
    }
    confirmations = pan_confirmations
    overrides = account_overrides

    existing_imp = conn.execute(
        "SELECT id, status, summary FROM import_files WHERE sha256 = ? AND parser_version = ?",
        (preview.file_sha256, preview.parser_version),
    ).fetchone()
    if existing_imp is not None and existing_imp["status"] == "committed" and not force_reparse:
        return _RunOutcome(
            result=ImportResult(
                import_file_id=int(existing_imp["id"]),
                file_sha256=preview.file_sha256,
                already_imported=True,
                inserted_events=0,
                skipped_duplicates=preview.duplicate_count,
                inserted_snapshots=0,
                warnings=preview.warnings,
            ),
            groups={},
            snapshots={},
            captured=None,
            inserted_event_ids={},
            stored_settlements=[],
        )

    # Ledger rows of this file's current commit all have ids above `ledger_id_floor`, so a user
    # change to a row of an earlier, undone commit of the same file can be told apart (#89).
    # A forced re-parse of a still-committed file continues that commit and keeps it.
    ledger_end = int(conn.execute("SELECT COALESCE(MAX(id), 0) FROM ledger_events").fetchone()[0])
    summary: dict[str, object] = {
        "warnings": preview.warnings,
        "ledger_id_floor": _ledger_id_floor(existing_imp, ledger_end),
    }

    if existing_imp is not None:
        import_file_id = int(existing_imp["id"])
        conn.execute(
            "UPDATE import_files SET filename = ?, status = 'committed', imported_at = ?, summary = ? WHERE id = ?",
            (preview.filename, now, json.dumps(summary), import_file_id),
        )
        conn.execute(
            "DELETE FROM statement_snapshots WHERE import_file_id = ?",
            (import_file_id,),
        )
        conn.execute(
            "DELETE FROM statement_account_lists WHERE import_file_id = ?",
            (import_file_id,),
        )
    else:
        cur = conn.execute(
            """
            INSERT INTO import_files (sha256, filename, parser_version, source_kind, imported_at, status, summary)
            VALUES (?, ?, ?, ?, ?, 'committed', ?)
            """,
            (
                preview.file_sha256,
                preview.filename,
                preview.parser_version,
                preview.source_kind,
                now,
                json.dumps(summary),
            ),
        )
        import_file_id = int(cur.lastrowid)

    account_ids: dict[str, int] = {}
    account_pans: dict[str, str | None] = {}
    account_identities: dict[str, tuple[str, str, str]] = {}
    for acc in preview.accounts:
        pan = confirmations.get(acc.account_key) or acc.detected_pan
        if pan and not PAN_FORMAT_RE.match(pan):
            raise IngestionError(f"Invalid detected PAN '{mask_pan(pan)}' for {acc.external_id}.")
        if pan:
            _upsert_pan(conn, pan, now)
        if acc.account_key in overrides:
            acc_id = overrides[acc.account_key]
            if pan:
                conn.execute(
                    "UPDATE accounts SET owner_pan = ?, owner_confirmed_at = ? "
                    "WHERE id = ? AND owner_pan IS NULL",
                    (pan, now, acc_id),
                )
        else:
            acc_id = _upsert_account(conn, acc, pan, now)
        acc_row = conn.execute(
            "SELECT owner_pan, kind, institution, external_id FROM accounts WHERE id = ?",
            (acc_id,),
        ).fetchone()
        account_ids[acc.account_key] = acc_id
        account_pans[acc.account_key] = acc_row["owner_pan"]
        account_identities[acc.account_key] = (
            acc_row["kind"], acc_row["institution"], acc_row["external_id"],
        )
        conn.execute(
            """
            INSERT INTO import_file_coverage (import_file_id, account_id, coverage_start, coverage_end)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(import_file_id, account_id) DO UPDATE SET
                coverage_start = excluded.coverage_start,
                coverage_end = excluded.coverage_end
            """,
            (
                import_file_id,
                acc_id,
                acc.coverage_start.isoformat() if acc.coverage_start else None,
                acc.coverage_end.isoformat() if acc.coverage_end else None,
            ),
        )
        if (
            preview.source_kind in ("cas_cdsl", "cas_nsdl")
            and acc.kind == "demat"
            and acc.coverage_end is not None
            and acc.account_key not in secondary_joint_keys
        ):
            conn.execute(
                """
                INSERT INTO statement_account_lists (
                    import_file_id, account_id, as_of, complete, source_kind
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(import_file_id, account_id, as_of) DO UPDATE SET
                    complete = excluded.complete,
                    source_kind = excluded.source_kind
                """,
                (
                    import_file_id,
                    acc_id,
                    acc.coverage_end.isoformat(),
                    1 if acc.listing_complete else 0,
                    preview.source_kind,
                ),
            )

    instrument_ids: dict[str, int] = {}
    for inst_key, inst in preview.instruments.items():
        instrument_ids[inst_key] = _upsert_instrument(conn, inst)

    active_count_cache: dict[tuple[str, int, str], int] = {}

    def _occurrences_held(acc_id: int, ev: ParsedEvent) -> int:
        ckey = (preview.source_kind, acc_id, ev.dedup_key)
        if ckey not in active_count_cache:
            active_count_cache[ckey] = len(
                _active_events_for_dedup(conn, preview.source_kind, acc_id, ev.dedup_key)
            ) + _user_suppressed_count_for_dedup(
                conn, preview.source_kind, acc_id, ev.dedup_key
            )
        return active_count_cache[ckey]

    def _check_duplicate_is_held(diff: DiffEvent, acc_id: int, inst_id: int) -> None:
        """Refuse a commit whose preview called a row a duplicate of a row that is gone now."""
        ev = diff.event
        if ev.occurrence_index < _occurrences_held(acc_id, ev):
            return
        raise IngestionError("Commit refused: a duplicate row changed. Preview the file again.")

    if not dry_run:
        for diff in preview.diff_events:
            if diff.held_duplicate:
                ev = diff.event
                _check_duplicate_is_held(
                    diff, account_ids[ev.account_key], instrument_ids[ev.instrument_key]
                )

    incoming_rows: list[IncomingRow] = []
    conflict_actions = {}
    for diff in preview.diff_events:
        if diff.status != "conflict":
            continue
        if diff.row_index in resolutions:
            action = resolutions[diff.row_index]
        elif diff.default_resolution:
            action = diff.default_resolution
        else:
            action = "keep_both" if include_conflicts else "skip"
        conflict_actions[diff.row_index] = action
    replaced_ids = frozenset(
        diff.conflicting_event_id
        for diff in preview.diff_events
        if conflict_actions.get(diff.row_index) == "replace_existing"
        and diff.conflicting_event_id is not None
    )
    for diff in preview.diff_events:
        ev = diff.event
        if diff.status == "duplicate":
            continue
        is_dep_candidate = _is_depository_event(ev)
        if diff.status == "conflict":
            action = conflict_actions.get(diff.row_index, resolutions.get(diff.row_index))
            if action == "skip":
                continue
        else:
            action = None
        if ev.event_type not in BROKER_EVENT_TYPES and not is_dep_candidate:
            continue
        acc_id = account_ids[ev.account_key]
        if action != "keep_both":
            held = _occurrences_held(acc_id, ev)
            if replaced_ids and ev.occurrence_index < held:
                held -= sum(
                    r["id"] in replaced_ids
                    for r in _active_events_for_dedup(
                        conn, preview.source_kind, acc_id, ev.dedup_key,
                    )
                )
            if ev.occurrence_index < held:
                continue
        incoming_rows.append(
            IncomingRow(
                row_index=diff.row_index,
                event=ev,
                pan=account_pans[ev.account_key],
                instrument_id=instrument_ids[ev.instrument_key],
                account_identity=account_identities[ev.account_key],
                instrument_name=preview.instruments[ev.instrument_key].name,
                isin=preview.instruments[ev.instrument_key].isin,
                instrument_kind=preview.instruments[ev.instrument_key].kind,
            )
        )

    instrument_id_list = sorted(
        {int(row.instrument_id) for row in incoming_rows if row.instrument_id is not None}
    )
    as_of = snapshot_as_of or today_ist()
    skip_live = not capture_live and not any(_is_depository_event(r.event) for r in incoming_rows)
    if skip_live:
        accounts_now = load_accounts(conn)
        pre_live = LiveState(events_by_id={}, accounts=accounts_now, matches={}, labels={})
    elif pre_live_override is not None:
        # The preview baseline state already loaded and matched these source rows; refresh the
        # account map because this transaction may have just upserted new accounts.
        fresh_accounts = load_accounts(conn)
        labels = {
            aid: f"{acc.institution} · {acc.external_id}"
            for aid, acc in fresh_accounts.items()
        }
        pre_live = LiveState(
            events_by_id=pre_live_override.events_by_id,
            accounts=fresh_accounts,
            matches=pre_live_override.matches,
            labels=labels,
        )
    else:
        pre_live = capture_live_state(conn, instrument_id_list, as_of=as_of)
    account_by_key: dict[str, Account] = {}
    for acc_key, acc_id in account_ids.items():
        acc = pre_live.accounts.get(acc_id)
        if acc is not None:
            account_by_key[acc_key] = acc

    dep_by_pi: dict[tuple[str, int], list[IncomingRow]] = defaultdict(list)
    other_by_pi: dict[tuple[str, int], list[IncomingRow]] = defaultdict(list)
    for row in incoming_rows:
        if row.pan is None or row.instrument_id is None:
            continue
        pi = (row.pan, int(row.instrument_id))
        if _is_depository_event(row.event):
            dep_by_pi[pi].append(row)
        elif row.event.event_type in BROKER_EVENT_TYPES:
            other_by_pi[pi].append(row)

    current_groups: dict[str, _GroupRunInfo] = {}
    for pi, rows in dep_by_pi.items():
        pan, iid = pi
        first = rows[0]
        gkey = f"{pan}:{first.event.instrument_key}"
        has_broker = any(
            r.event.event_type in BROKER_EVENT_TYPES for r in other_by_pi.get(pi, [])
        )
        if not has_broker:
            for ev in pre_live.events_by_id.values():
                if ev.instrument_id != iid:
                    continue
                acc = pre_live.accounts.get(ev.account_id)
                if (
                    acc is None
                    or acc.status != "active"
                    or acc.superseded_by is not None
                    or acc.owner_pan != pan
                    or acc.kind not in DEPOSITORY_ACCOUNT_KINDS
                ):
                    continue
                if ev.event_type in BROKER_EVENT_TYPES and not ev.detail.get(DEPOSITORY_TXN_KEY):
                    has_broker = True
                    break
        inst = preview.instruments.get(first.event.instrument_key)
        inst_row = conn.execute(
            "SELECT name, isin FROM instruments WHERE id = ?", (iid,)
        ).fetchone()
        inst_name = (
            inst_row["name"]
            if inst_row is not None
            else (inst.name if inst is not None else (first.instrument_name or first.event.instrument_key))
        )
        inst_isin = (
            inst_row["isin"] if inst_row is not None else (inst.isin if inst is not None else first.isin)
        )
        current_groups[gkey] = _GroupRunInfo(
            group_key=gkey,
            pan=pan,
            instrument_id=iid,
            instrument_key=first.event.instrument_key,
            instrument_name=inst_name,
            isin=inst_isin,
            row_indices=tuple(sorted(r.row_index for r in rows)),
            kept_row_indices=(),
            has_broker_trades=has_broker,
        )

    expected_by_current: dict[str, DepositoryGroupPreview] = {}
    chosen_answers: dict[str, str] = {}
    if not dry_run:
        # Pair preview groups with current groups. A PAN confirmation may change the effective
        # PAN since preview (for example overriding a detected PAN), so fall back to the
        # instrument key when it identifies one remaining group.
        remaining_preview = {g.group_key: g for g in preview.depository_groups}
        for gkey in list(current_groups):
            pg = remaining_preview.pop(gkey, None)
            if pg is not None:
                expected_by_current[gkey] = pg
        for gkey, ginfo in current_groups.items():
            if gkey in expected_by_current:
                continue
            candidates = [
                pg
                for pg in remaining_preview.values()
                if pg.instrument_key == ginfo.instrument_key
            ]
            if len(candidates) == 1:
                pg = candidates[0]
                expected_by_current[gkey] = pg
                remaining_preview.pop(pg.group_key, None)
        if remaining_preview:
            pg = next(iter(remaining_preview.values()))
            raise IngestionError(
                f"Commit refused: the preview no longer matches the ledger for "
                f"{pg.instrument_name}: this depository group is no longer in the import. "
                "Preview the file again."
            )
        for gkey, ginfo in current_groups.items():
            pg = expected_by_current.get(gkey)
            if pg is None:
                raise IngestionError(
                    f"Commit refused: the preview no longer matches the ledger for "
                    f"{ginfo.instrument_name}: this depository group was not in the preview. "
                    "Preview the file again."
                )
            if tuple(sorted(pg.row_indices)) != tuple(sorted(ginfo.row_indices)):
                raise IngestionError(
                    f"Commit refused: the preview no longer matches the ledger for "
                    f"{ginfo.instrument_name}: the rows in this depository group changed. "
                    "Preview the file again."
                )
            ans = group_answers.get(gkey)
            if ans is None:
                ans = group_answers.get(pg.group_key)
            if pg.question_kind is not None and ans is None:
                raise IngestionError(
                    "1 depository group needs an answer: unmatched rows are not settled by broker "
                    "trades, so choose to add or skip each group. Preview the file again to see them."
                )
            chosen_answers[gkey] = ans or "add"

    for gkey, ginfo in current_groups.items():
        pi = (ginfo.pan, ginfo.instrument_id)
        dep_rows = dep_by_pi.get(pi, [])
        if dry_run:
            answer = dry_run_answer or "add"
            use_skip = answer == "skip" and ginfo.has_broker_trades
        else:
            pg = expected_by_current[gkey]
            answer = chosen_answers.get(gkey, "add")
            use_skip = answer == "skip" and pg.question_kind is not None
        if use_skip:
            kept = select_settled_rows(
                pre_live,
                ginfo.pan,
                ginfo.instrument_id,
                dep_rows,
                other_by_pi.get(pi, []),
                account_by_key=account_by_key,
                source_kind=preview.source_kind,
            )
        else:
            kept = {r.row_index for r in dep_rows}
        ginfo.kept_row_indices = tuple(sorted(kept))

    row_group: dict[int, str] = {}
    for gkey, ginfo in current_groups.items():
        for ridx in ginfo.row_indices:
            row_group[ridx] = gkey

    inserted_event_ids: dict[int, int] = {}
    for diff in preview.diff_events:
        if diff.status == "duplicate":
            continue
        action = "insert"
        if diff.status == "conflict":
            action = conflict_actions[diff.row_index]
            if action == "add":
                raise IngestionError(
                    f"Row #{diff.row_index} is a conflict: choose skip, keep_both or replace_existing."
                )
            if action == "skip":
                skipped_dups += 1
                continue
            if action == "keep_both" and diff.event.occurrence_index < _user_suppressed_count_for_dedup(
                conn, preview.source_kind, account_ids[diff.event.account_key], diff.event.dedup_key
            ):
                # The user deleted or edited this row: keeping it beside another does not bring it back.
                skipped_dups += 1
                continue
            if action == "replace_existing":
                if diff.conflicting_event_id is None:
                    raise IngestionError(
                        f"Conflict row #{diff.row_index} has no conflicting_event_id to replace."
                    )
                # A row this commit would skip (it is held, or the user deleted or edited it, in the
                # account it is filed to; the preview may have seen another) replaces nothing.
                replacing = diff.event
                others = [
                    r
                    for r in _active_events_for_dedup(
                        conn, preview.source_kind, account_ids[replacing.account_key], replacing.dedup_key
                    )
                    if int(r["id"]) != int(diff.conflicting_event_id)
                ]
                if replacing.occurrence_index < len(others) + _user_suppressed_count_for_dedup(
                    conn, preview.source_kind, account_ids[replacing.account_key], replacing.dedup_key
                ):
                    skipped_dups += 1
                    continue
                if _append_reversal_for_event(
                    conn,
                    diff.conflicting_event_id,
                    import_file_id,
                    now,
                    {"reason": "replace_existing"},
                ):
                    active_count_cache.clear()

        ev = diff.event
        acc_id = account_ids[ev.account_key]
        inst_id = instrument_ids[ev.instrument_key]
        ckey = (preview.source_kind, acc_id, ev.dedup_key)
        held = _occurrences_held(acc_id, ev)
        if action != "keep_both" and ev.occurrence_index < held:
            skipped_dups += 1
            continue

        is_dep = _is_depository_event(ev)
        gkey = row_group.get(diff.row_index)
        if (
            is_dep
            and gkey is not None
            and diff.row_index not in set(current_groups[gkey].kept_row_indices)
        ):
            skipped_dups += 1
            continue
        detail = dict(ev.detail)
        if is_dep and gkey is not None and not dry_run:
            pg = expected_by_current.get(gkey)
            if (
                pg is not None
                and pg.question_kind is not None
                and (asked is None or gkey in asked)
                and chosen_answers.get(gkey) == "add"
            ):
                detail[USER_ADDED_KEY] = True
        eid = _append_import_event(
            conn, import_file_id, preview.source_kind, acc_id, inst_id,
            ev.dedup_key, ev.occurrence_index, _import_event_values(ev, detail), now,
            origin_of(diff.row_index) if origin_of is not None else None,
        )
        inserted_event_ids[diff.row_index] = eid
        active_count_cache[ckey] += 1

        count_new = True
        if is_dep and gkey is not None and not dry_run:
            pg = expected_by_current.get(gkey)
            if pg is not None and pg.has_broker_trades:
                if pg.question_kind is None or diff.row_index in pg.skip_row_indices:
                    count_new = False
        if count_new:
            inserted_events += 1

    for snap in preview.snapshots:
        if snap.account_key in secondary_joint_keys:
            continue
        acc_id = account_ids[snap.account_key]
        inst_id = instrument_ids[snap.instrument_key]

        conn.execute(
            """
            INSERT INTO statement_snapshots (
                import_file_id, account_id, instrument_id, as_of,
                reported_units, reported_value, source_kind
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                import_file_id,
                acc_id,
                inst_id,
                snap.as_of.isoformat(),
                str(snap.reported_units),
                str(snap.reported_value) if snap.reported_value is not None else None,
                preview.source_kind,
            ),
        )
        inserted_snaps += 1

    group_specs = {
        gkey: (ginfo.pan, ginfo.instrument_id) for gkey, ginfo in current_groups.items()
    }
    post_as_of = snapshot_as_of or today_ist()
    if group_specs:
        post_state = capture_state(
            conn, group_specs, instrument_id_list, as_of=post_as_of
        )
    elif skip_live:
        post_state = CapturedState(snapshots={}, live=pre_live)
    else:
        post_state = CapturedState(
            snapshots={},
            live=capture_live_state(conn, instrument_id_list, as_of=post_as_of),
        )

    if not dry_run:
        for gkey, ginfo in current_groups.items():
            pg = expected_by_current[gkey]
            chosen = chosen_answers.get(gkey, "add")
            expected_snap = pg.add_snapshot if chosen == "add" else pg.skip_snapshot
            actual_snap = post_state.snapshots.get(gkey, GroupSnapshot())
            group_label = (
                f"{ginfo.instrument_name} ({mask_pan(ginfo.pan)})"
                if ginfo.pan
                else ginfo.instrument_name
            )
            if expected_snap is None or actual_snap != expected_snap:
                raise IngestionError(
                    f"Commit refused: the preview no longer matches the ledger for "
                    f"{group_label} ({chosen}). Preview the file again."
                )
            if chosen == "skip" and pg.question_kind is not None:
                if tuple(sorted(ginfo.kept_row_indices)) != tuple(sorted(pg.skip_row_indices)):
                    raise IngestionError(
                        f"Commit refused: the preview no longer matches the ledger for "
                        f"{group_label} (skip). Preview the file again."
                    )

    relevant_pairs = {
        (row.pan, int(row.instrument_id))
        for row in incoming_rows
        if row.pan is not None and row.instrument_id is not None
    }
    stored_settlements = stored_settlements_from_states(
        pre_live, post_state.live, relevant_pairs, set(instrument_id_list)
    )
    settled_events = 0
    for ridx, eid in inserted_event_ids.items():
        gkey = row_group.get(ridx)
        if gkey is None:
            continue
        if not current_groups[gkey].has_broker_trades:
            continue
        match = post_state.live.matches.get(eid)
        if match is not None and match.settled > Decimal("0"):
            settled_events += 1

    if record and not dry_run:
        _store_commit(
            conn,
            preview,
            seq=commit_seq,
            import_file_id=import_file_id,
            account_ids=account_ids,
            instrument_ids=instrument_ids,
            account_pans=account_pans,
            confirmations=confirmations,
            conflict_actions=conflict_actions,
            answers={
                gkey: ans
                for gkey, ans in chosen_answers.items()
                if expected_by_current[gkey].question_kind is not None
            },
            force_reparse=force_reparse,
        )

    return _RunOutcome(
        result=ImportResult(
            import_file_id=import_file_id,
            file_sha256=preview.file_sha256,
            already_imported=False,
            inserted_events=inserted_events,
            skipped_duplicates=skipped_dups,
            inserted_snapshots=inserted_snaps,
            warnings=preview.warnings,
            settled_events=settled_events,
            settled_stored_rows=len(stored_settlements),
        ),
        groups=current_groups,
        snapshots=post_state.snapshots,
        captured=post_state,
        inserted_event_ids=inserted_event_ids,
        stored_settlements=stored_settlements,
    )


def _is_opening_only(detail: Mapping[str, object]) -> bool:
    return bool(detail.get("opening_balance_only") or detail.get("demat_opening_balance"))



# --------------------------------------------------------------------------------------
# What each import contained, and undo by replay
# --------------------------------------------------------------------------------------


def _store_commit(
    conn: sqlite3.Connection,
    preview: ImportPreview,
    *,
    seq: int,
    import_file_id: int,
    account_ids: Mapping[str, int],
    instrument_ids: Mapping[str, int],
    account_pans: Mapping[str, str | None],
    confirmations: Mapping[str, str],
    conflict_actions: Mapping[int, str],
    answers: Mapping[str, str],
    force_reparse: bool,
) -> None:
    """Save the parsed statement and every choice needed to commit it again (`import_commits`).

    A replay sees what the commit ended with: the account of every statement account, the PAN the
    user gave for each (the preview a replay makes is the one made with it), the answers, the
    ignore list, and the PAN and status of every account. `beside` lists, for each row the commit
    kept without a conflict answer (new or duplicate), the same-day and cross-source rows that
    were active next to it when the commit finished. A replay in which that row is a conflict (no one was asked then)
    keeps both when its partner is one of them, since it was never in the way, and replaces the
    partner otherwise. `held` says, for every row that was already held (a duplicate), the origin of
    the row that held it: that row is the same row, so a change made on it is a change to this
    file's row once the file that made it is gone.
    """
    events = [d.event for d in sorted(preview.diff_events, key=lambda d: d.row_index)]
    held: dict[str, str] = {}
    for d in preview.diff_events:
        if d.held_event_id is None:
            continue
        origin = conn.execute(
            "SELECT origin FROM ledger_events WHERE id = ?", (d.held_event_id,)
        ).fetchone()[0]
        if origin is not None:
            held[str(d.row_index)] = origin
    # For each conflict row, the origin of the row its answer was about.
    partners: dict[str, str] = {}
    for d in preview.diff_events:
        if d.status == "conflict" and d.conflicting_event_id is not None:
            origin = conn.execute(
                "SELECT origin FROM ledger_events WHERE id = ?", (d.conflicting_event_id,)
            ).fetchone()[0]
            if origin is not None:
                partners[str(d.row_index)] = origin
    beside: dict[str, list[str]] = {}
    for d in preview.diff_events:
        ev = d.event
        # A row that was answered replace or keep both is in the ledger, beside the rows it left.
        kept = d.status == "conflict" and conflict_actions.get(d.row_index) in ("keep_both", "replace_existing")
        if not (d.held_duplicate or d.status == "new" or kept) or ev.detail.get("cdsl_depository_txn"):
            continue
        acc_id, inst_id = account_ids[ev.account_key], instrument_ids[ev.instrument_key]
        pan = account_pans[ev.account_key]
        # Every account of the PAN, whichever account a replay's preview looks at.
        same_pan = [
            int(r[0])
            for r in conn.execute("SELECT id FROM accounts WHERE owner_pan = ? AND id != ?", (pan, acc_id))
        ] if pan else []
        found = [r for a in (acc_id, *same_pan) for r in _same_day_conflicts(conn, a, inst_id, ev)]
        if pan and not _is_opening_only(ev.detail):
            found += _cross_source_conflicts(conn, pan, inst_id, None, ev)
        if found:
            origins = {
                o
                for r in found
                if (o := conn.execute("SELECT origin FROM ledger_events WHERE id = ?", (r["id"],)).fetchone()[0])
            }
            if origins:
                beside[str(d.row_index)] = sorted(origins)
    content = {
        "statement": statement_to_json(
            preview.accounts, preview.instruments, events, preview.snapshots
        ),
        "account_ids": dict(account_ids),
        "confirmations": dict(confirmations),
        "account_states": account_states(conn),
        "instrument_ids": dict(instrument_ids),
        "resolutions": {str(i): act for i, act in conflict_actions.items()},
        "answers": dict(answers),
        "beside": beside,
        "partners": partners,
        "held": held,
        "ignored": list_ignored_instruments(conn),
        "force_reparse": force_reparse,
    }
    assert seq == next_seq(conn, "import_commits")
    instruments = json.dumps(sorted(set(instrument_ids.values())))
    text = json.dumps(content)
    sha = content_checksum(text)
    conn.execute(
        "INSERT INTO import_commits (seq, import_file_id, instruments, content, content_sha, checksum) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (seq, import_file_id, instruments, text, sha, commit_checksum(seq, import_file_id, instruments, sha)),
    )
    note_saved(conn, commits_scope(import_file_id), seq)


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


def _scratch_db(conn: sqlite3.Connection, scope: list[int]) -> sqlite3.Connection:
    """An empty in-memory ledger with the real schema and the rows the import code reads.

    PANs, accounts, instruments and settings come over with their ids, and so do the reference
    rows of the instruments being replayed. Every file starts out undone: the replay commits the
    surviving ones again. No ledger rows, snapshots or stored content are copied.
    """
    db = sqlite3.connect(":memory:", isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    for sql_file in sorted(migrations.MIGRATIONS_DIR.glob("*.sql")):
        for stmt in migrations.split_statements(sql_file.read_text(encoding="utf-8")):
            db.execute(stmt)
    for table in ("pans", "accounts", "instruments", "app_settings"):
        _copy_rows(conn, db, f"SELECT * FROM {table}", table)
    _copy_rows(
        conn,
        db,
        "SELECT id, sha256, filename, parser_version, source_kind, imported_at, "
        "'reversed' AS status FROM import_files",
        "import_files",
    )
    _copy_rows(conn, db, "SELECT * FROM statement_account_lists", "statement_account_lists")
    for table in ("corporate_actions", "prices", "scheme_classification", "nav_2018_01_31"):
        for part in _chunks(scope):
            marks = ",".join("?" * len(part))
            _copy_rows(
                conn, db, f"SELECT * FROM {table} WHERE instrument_id IN ({marks})", table, part
            )
    return db


def _detail_dict(text: object) -> dict[str, Any]:
    try:
        detail = json.loads(str(text or "{}"))
    except json.JSONDecodeError:
        return {}
    return detail if isinstance(detail, dict) else {}


def _user_flags(reversal: sqlite3.Row) -> tuple[bool, bool] | None:
    detail = _detail_dict(reversal["detail"])
    flags = (bool(detail.get("user_deleted")), bool(detail.get("user_edited")))
    return flags if any(flags) else None


def _kept_rows(rows: Iterable[sqlite3.Row]) -> list[tuple[sqlite3.Row, sqlite3.Row | None]]:
    """Rows that are active, or reversed by the user (`(row, user reversal)`), in id order.

    Other reversed rows are gone: nothing later reads them. A reversal by the user stays, because
    it makes the row count as "deleted or edited" when its file is imported again (#89).
    """
    rows = list(rows)
    reversal_of: dict[int, sqlite3.Row] = {}
    for r in rows:
        if r["event_type"] == "REVERSAL" and r["related_event_id"] is not None:
            reversal_of.setdefault(int(r["related_event_id"]), r)
    kept: list[tuple[sqlite3.Row, sqlite3.Row | None]] = []
    for r in rows:
        if r["event_type"] == "REVERSAL":
            continue
        rev = reversal_of.get(int(r["id"]))
        if rev is None:
            kept.append((r, None))
        elif _user_flags(rev) is not None:
            kept.append((r, rev))
    return kept


def _signature(row: sqlite3.Row, user_reversal: sqlite3.Row | None) -> tuple[object, ...]:
    """What makes a live row and a replayed row one row, whatever their ids are.

    The origin names the row. The rest says it is still the row it was: the file that holds it, its
    values, its settle date, its own detail and whether the user deleted or edited it. A live row
    whose origin is in the replay with other contents is reversed and the replay's appended.
    """
    return (
        row["origin"],
        row["import_file_id"],
        row_values(row),
        row["settle_date"],
        json.dumps(detail_of_row(row["detail"]), sort_keys=True),
        _user_flags(user_reversal) if user_reversal is not None else None,
    )


_OWN_FILE = object()  # `_insert_row_copy`: keep the file the row has


def _insert_row_copy(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    *,
    related_event_id: int | None,
    detail: Mapping[str, object],
    created_at: str | None = None,
    import_file_id: int | None | object = _OWN_FILE,
) -> int:
    """Append a copy of a ledger row, on the next free `occurrence_index` of its identity."""
    file_id = row["import_file_id"] if import_file_id is _OWN_FILE else import_file_id
    dedup_key = row["dedup_key"]
    if row["event_type"] == "REVERSAL":
        # A reversal's key is made from the id of the row it reverses, which is another row here.
        dedup_key = hashlib.sha256(f"REVERSAL|{related_event_id}".encode()).hexdigest()[:32]
    occurrence = int(row["occurrence_index"])
    while conn.execute(
        "SELECT 1 FROM ledger_events WHERE source_kind = ? AND account_id = ? "
        "AND dedup_key = ? AND occurrence_index = ?",
        (row["source_kind"], row["account_id"], dedup_key, occurrence),
    ).fetchone():
        occurrence += 1
    cur = conn.execute(
        """
        INSERT INTO ledger_events (
            event_type, account_id, instrument_id, trade_date, settle_date, quantity, price,
            amount, fees, currency, related_event_id, source_kind, import_file_id, dedup_key,
            occurrence_index, detail, created_at, origin
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            row["event_type"], row["account_id"], row["instrument_id"], row["trade_date"],
            row["settle_date"], row["quantity"], row["price"], row["amount"], row["fees"],
            row["currency"], related_event_id, row["source_kind"], file_id,
            dedup_key, occurrence, json.dumps(detail), created_at or row["created_at"],
            row["origin"],
        ),
    )
    return int(cur.lastrowid)


def _is_active(conn: sqlite3.Connection, event_id: int) -> bool:
    return (
        conn.execute(
            "SELECT 1 FROM ledger_events le WHERE le.id = ? AND NOT EXISTS ("
            "SELECT 1 FROM ledger_events r "
            "WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id)",
            (event_id,),
        ).fetchone()
        is not None
    )


def _stands(conn: sqlite3.Connection, event_id: int) -> bool:
    """The row is active, or the user edited it and the row the edit made (or its edits) is."""
    if _is_active(conn, event_id):
        return True
    if conn.execute(
        "SELECT 1 FROM ledger_events r WHERE r.event_type = 'REVERSAL' AND r.related_event_id = ? "
        "AND json_extract(r.detail, '$.user_edited') = 1",
        (event_id,),
    ).fetchone() is None:
        return False
    return any(
        _stands(conn, int(r[0]))
        for r in conn.execute(
            "SELECT id FROM ledger_events WHERE json_extract(detail, '$.edited_from_event_id') = ?",
            (event_id,),
        )
    )


@dataclasses.dataclass(frozen=True)
class _StoredCommit:
    """One row of `import_commits`, read: everything a replay needs to commit it again."""

    seq: int
    import_file_id: int
    instruments: frozenset[int]
    statement: ParsedStatement
    instrument_ids: dict[str, int]
    account_ids: dict[str, int]
    confirmations: dict[str, str]  # the PAN given for each statement account when it was committed
    account_states: dict[int, tuple[str | None, str, int | None]]  # account -> PAN, status, superseded_by when it finished
    resolutions: dict[str, str]
    answers: dict[str, str]
    beside: dict[str, frozenset[str]]  # statement row -> origins of the rows beside it
    partners: dict[str, str]  # conflict row -> origin of the row its answer was about
    held: dict[int, str]  # statement row -> origin of the row that already held it
    ignored: list[dict[str, Any]]
    force_reparse: bool


def _parse_states(saved: dict[str, Any]) -> dict[int, tuple[str | None, str, int | None]]:
    return {
        int(k): (None if v[0] is None else str(v[0]), str(v[1]), None if v[2] is None else int(v[2]))
        for k, v in saved.items()
    }


@dataclasses.dataclass(frozen=True)
class _StoredAction:
    """One row of `user_actions`, read."""

    seq: int
    after_commit: int
    kind: str
    instrument_id: int
    origin: str | None  # of the row it was made on (edit, delete) or made (add)
    row: dict[str, Any]  # an added row, whole
    args: dict[str, Any]
    account_states: dict[int, tuple[str | None, str, int | None]]  # the accounts as they were then


def _damaged_commit(import_file_id: int) -> IngestionError:
    return IngestionError(
        f"The saved copy of what import #{import_file_id} contained is damaged, so an undo that "
        "needs it can't be done safely. Nothing was changed."
    )


def _damaged_action() -> IngestionError:
    return IngestionError(
        "A saved record of a change made to the ledger is damaged, so an undo can't be done "
        "safely. Nothing was changed."
    )


def _check_saved_records(conn: sqlite3.Connection) -> None:
    """Check the checksum of every saved import and user action, before any is used or skipped.

    An undo decides from `instruments`, the order and the file which records it reads and which
    it leaves out, so a damaged one anywhere refuses the undo, whatever it is for.
    """
    for r in conn.execute(
        "SELECT seq, import_file_id, instruments, content_sha, checksum FROM import_commits"
    ):
        if r["checksum"] != commit_checksum(
            r["seq"], r["import_file_id"], r["instruments"], r["content_sha"]
        ):
            raise _damaged_commit(int(r["import_file_id"]))
    for r in conn.execute(
        "SELECT seq, after_commit, kind, instrument_id, content_sha, checksum FROM user_actions"
    ):
        if r["checksum"] != action_checksum(
            r["seq"], r["after_commit"], r["kind"], r["instrument_id"], r["content_sha"]
        ):
            raise _damaged_action()
    # Every saved set adds up with its count (see `saved_records`): none has lost a record, in the
    # middle or at the end, or has one that came from elsewhere.
    for scope in saved_sets_off(conn):
        if scope.startswith("commits:"):
            raise _damaged_commit(int(scope.split(":")[1]))
        raise _damaged_action()


def _stored_instruments(row: sqlite3.Row) -> frozenset[int]:
    """The instruments a stored commit touches (its checksum has been checked)."""
    return frozenset(json.loads(row["instruments"]))


def _load_commit(conn: sqlite3.Connection, row: sqlite3.Row) -> _StoredCommit:
    """Read the content of a commit; one that does not match its checksum is refused.

    The one place the stored JSON is parsed. Its own commit is never read.
    """
    file_id = int(row["import_file_id"])
    file_row = conn.execute(
        "SELECT source_kind, parser_version FROM import_files WHERE id = ?", (file_id,)
    ).fetchone()
    content_text = conn.execute(
        "SELECT content FROM import_commits WHERE seq = ?", (row["seq"],)
    ).fetchone()[0]
    if content_checksum(content_text) != row["content_sha"]:
        raise _damaged_commit(file_id)
    try:
        content = json.loads(content_text)
        statement = statement_from_json(
            content["statement"],
            source_kind=file_row["source_kind"],
            parser_version=file_row["parser_version"],
        )
        loaded = _StoredCommit(
            seq=int(row["seq"]),
            import_file_id=file_id,
            instruments=_stored_instruments(row),
            statement=statement,
            instrument_ids=content["instrument_ids"],
            account_ids=content["account_ids"],
            confirmations=content["confirmations"],
            account_states=_parse_states(content["account_states"]),
            resolutions=content["resolutions"],
            answers=content["answers"],
            beside={str(k): frozenset(str(o) for o in v) for k, v in content["beside"].items()},
            partners={str(k): str(v) for k, v in content["partners"].items()},
            held={int(k): str(v) for k, v in content["held"].items()},
            ignored=content["ignored"],
            force_reparse=content["force_reparse"],
        )
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError):
        raise _damaged_commit(file_id) from None
    # The accounts and instruments it names may be gone from this database since.
    for table, ids in (
        ("instruments", loaded.instrument_ids.values()),
        ("accounts", loaded.account_ids.values()),
    ):
        wanted = set(ids)
        found = {
            int(r[0])
            for part in _chunks(sorted(wanted))
            for r in conn.execute(
                f"SELECT id FROM {table} WHERE id IN ({','.join('?' * len(part))})", part
            )
        }
        if found != wanted:
            raise IngestionError(
                f"Import #{file_id} names an account or instrument that no longer exists, so this "
                "undo can't be done safely. Nothing was changed."
            )
    return loaded


def _load_actions(conn: sqlite3.Connection, scope: list[int]) -> list[_StoredAction]:
    """The user actions on these instruments, read (their checksums have been checked)."""
    found: list[_StoredAction] = []
    for part in _chunks(scope):
        for r in conn.execute(
            f"SELECT * FROM user_actions WHERE instrument_id IN ({','.join('?' * len(part))}) "
            "ORDER BY seq",
            part,
        ):
            if content_checksum(r["content"]) != r["content_sha"]:
                raise _damaged_action()
            try:
                content = json.loads(r["content"])
                states = _parse_states(content.pop("states"))
                found.append(
                    _StoredAction(
                        seq=int(r["seq"]),
                        after_commit=int(r["after_commit"]),
                        kind=str(r["kind"]),
                        instrument_id=int(r["instrument_id"]),
                        origin=content.get("origin"),
                        row=dict(content["row"]) if "row" in content else {},
                        args=dict(content["args"]) if "args" in content else dict(content),
                        account_states=states,
                    )
                )
            except (ValueError, KeyError, TypeError, AttributeError):
                raise _damaged_action() from None
    return found


def _sentence(exc: BaseException) -> str:
    text = str(exc).strip() or type(exc).__name__
    return text if text[-1] in ".!?" else text + "."


def _plain(value: object) -> str:
    """A number as a person writes it: no trailing zeros."""
    text = format(Decimal(str(value)), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


_NOT_ASKED = "Nothing in your other files explains them now, so you were not asked."

# What an undo says about a depository group that now needs an answer nobody gave, by what the
# file asked about: (decision kind, what was done, what to do if it is wrong). Every way out is
# one the app has: edit or delete a row in Holdings -> Ledger events.
_GROUP_DECISIONS: dict[str, tuple[str, str, str]] = {
    "credit": (
        "units_added",
        "{units} units of {name} were added with the cost unknown. " + _NOT_ASKED,
        "If you don't hold these units, delete the row in Holdings → Ledger events. If you do, "
        "edit it there to enter their cost and purchase date.",
    ),
    "bonus": (
        "bonus_added",
        "{units} bonus units of {name} were added at zero cost. " + _NOT_ASKED,
        "If they are not bonus units, edit the row in Holdings → Ledger events to enter their "
        "cost and purchase date, or delete it if you don't hold them.",
    ),
    "debit": (
        "units_removed",
        "{units} units of {name} were taken out of your holding by a debit in the statement. "
        + _NOT_ASKED,
        "If you still hold these units, delete the row in Holdings → Ledger events.",
    ),
    "market_sale": (
        "sale_price_unknown",
        "{units} units of {name} were recorded as sold on the exchange with the sale price "
        "unknown, so the sale is left out of capital gains. " + _NOT_ASKED,
        "To count the sale, edit the row in Holdings → Ledger events: change its type to SELL and "
        "enter the sale price (or import the broker's tradebook that has it). If you did not "
        "sell these units, delete the row there.",
    ),
}


def _group_decision(
    c: _StoredCommit, filename: str, instrument: str, units: Decimal, question_kind: str
) -> UndoDecision:
    kind, what, wrong = _GROUP_DECISIONS[question_kind]
    return UndoDecision(
        import_file_id=c.import_file_id,
        filename=filename,
        instrument=instrument,
        kind=kind,
        what_was_done=f"{filename}: " + what.format(units=_plain(units), name=instrument),
        if_wrong=wrong,
    )


def _conflict_decision(
    c: _StoredCommit,
    filename: str,
    parsed: ParsedStatement,
    event: ParsedEvent,
    partner: sqlite3.Row,
    *,
    kept_both: bool,
) -> UndoDecision:
    name = parsed.instruments[event.instrument_key].name
    other = partner["filename"] or "an entry made by hand"
    mine = f"{filename}'s {event.event_type.lower()} of {_plain(event.quantity)} on {event.trade_date}"
    theirs = f"{other}'s {partner['event_type'].lower()} of {_plain(partner['quantity'])} on {partner['trade_date']}"
    if kept_both:
        what = f"Kept both {name} rows: {mine} and {theirs}. They look like one trade; you were not asked."
        wrong = "If they are one trade, delete one of the two rows in Holdings → Ledger events."
    else:
        what = (
            f"{name}: {mine} replaced {theirs}. The two clash and you were not asked which to keep."
        )
        wrong = (
            f"If both are real, undo {filename} and import it again, choosing to keep both rows."
        )
    return UndoDecision(
        import_file_id=c.import_file_id,
        filename=filename,
        instrument=name,
        kind="kept_both" if kept_both else "replaced",
        what_was_done=what,
        if_wrong=wrong,
    )


class _Replay:
    """The imports and user actions of some instruments, run again on a scratch ledger."""

    def __init__(self, conn: sqlite3.Connection, target: int, scope: list[int], now: str) -> None:
        self.conn = conn
        self.target = target
        self.scope = set(scope)
        self.now = now
        self.db = _scratch_db(conn, scope)
        self.db.execute(
            "DELETE FROM statement_account_lists WHERE import_file_id = ?", (target,)
        )
        # What was decided where nobody was ever asked, until the replay is over and it is known
        # whether the result still stands: (file, row or group, what it was, the rows it is about).
        self._decided: list[tuple[int, str, Callable[[Decimal], UndoDecision], list[int], list[int]]] = []
        self.unasked: list[tuple[int, str]] = []  # (file, row or group) of each decision that stands
        # (commit, row or group, answer) of everything answered where nobody was asked, told or not
        self.defaults: list[tuple[int, str, str]] = []
        # (commit, statement row, answer, origin of the row it is about) of each answer made here: it
        # is saved with the commit, so that the next undo answers the same
        self.revised: list[tuple[int, str, str, str]] = []
        self.decisions: list[UndoDecision] = []  # what was done about each, in words
        self._same: dict[str, list[str]] = {}  # origin -> the origins that are the same row
        self._edited_from: dict[int, str | None] = {}  # edit number -> origin of the row it was made on

    def run(self, commits: list[_StoredCommit], actions: list[_StoredAction]) -> None:
        """Replay the commits and user actions in the order they happened.

        An action comes after every commit up to the one it was made after, and after the
        actions made before it. A row that a commit found already held by another file's row is
        the same row as that one: when the file that made it is gone, a change made on it goes to
        the row of the file that is left.
        """
        parent: dict[str, str] = {}

        def root(origin: str) -> str:
            while parent.setdefault(origin, origin) != origin:
                parent[origin] = parent[parent[origin]]
                origin = parent[origin]
            return origin

        for c in commits:
            for row, held in c.held.items():
                parent[root(f"c{c.seq}:{row}")] = root(held)
        group: dict[str, list[str]] = defaultdict(list)
        for origin in list(parent):
            group[root(origin)].append(origin)
        self._same = {origin: members for members in group.values() for origin in members}
        self._edited_from = {a.seq: a.origin for a in actions if a.kind == "edit"}
        timeline: list[tuple[tuple[int, int, int], _StoredCommit | _StoredAction]] = [
            ((c.seq, 0, 0), c) for c in commits
        ]
        timeline += [((a.after_commit, 1, a.seq), a) for a in actions]
        for _, item in sorted(timeline, key=lambda t: t[0]):
            if isinstance(item, _StoredCommit):
                self._commit(item)
            else:
                self._act(item)
        self.finish()

    def _commit(self, c: _StoredCommit) -> None:
        full = c.statement
        ids = c.instrument_ids
        keep = [i for i, e in enumerate(full.events) if ids[e.instrument_key] in self.scope]
        snapshots = [s for s in full.snapshots if ids[s.instrument_key] in self.scope]
        has_account_lists = (
            full.source_kind in ("cas_cdsl", "cas_nsdl")
            and any(a.kind == "demat" for a in full.accounts)
        )
        if not keep and not snapshots and not has_account_lists:
            return
        parsed = dataclasses.replace(
            full, events=[full.events[i] for i in keep], snapshots=snapshots
        )
        file_row = self.db.execute(
            "SELECT sha256, filename FROM import_files WHERE id = ?", (c.import_file_id,)
        ).fetchone()
        _save_ignored_instruments(self.db, c.ignored, now=self.now)
        # Each instrument is found again by what the statement says of it; if that is now another
        # instrument (or none), the rows would be filed to the wrong one.
        for key, inst in parsed.instruments.items():
            if ids[key] in self.scope:
                found = _find_existing_instrument(self.db, inst)
                if found is None or int(found["id"]) != int(ids[key]):
                    raise IngestionError(
                        f"Import #{c.import_file_id} would have to be imported again for this undo, "
                        f"and {inst.name} is no longer the same instrument it was filed to. "
                        "Nothing was changed."
                    )
        self._restore_accounts(c.account_states)
        preview = preview_statement(
            self.db,
            parsed,
            file_row["sha256"],
            file_row["filename"],
            force_reparse=c.force_reparse,
            pan_confirmations=c.confirmations,
            ask_depository=False,
        )
        resolutions: dict[int, str] = {}
        # (row or group, what was done given the units still added, its preview rows, other rows of
        # the replay it is about)
        pending: list[tuple[str, str, Callable[[Decimal], UndoDecision], tuple[int, ...], list[int]]] = []
        for n, diff in enumerate(preview.diff_events):
            if diff.status != "conflict":
                continue
            original = str(keep[diff.row_index])
            action = c.resolutions.get(original)
            # An answer was about one row: it applies to that row (or one that is the same row), also
            # when another clashing row comes before it now, and to nothing else.
            about = self._answered_row(c.partners.get(original), diff.clashing_event_ids)
            if action is not None and about is not None:
                preview.diff_events[n] = dataclasses.replace(diff, conflicting_event_id=about)
                resolutions[diff.row_index] = action
                continue
            # Against another row nobody was asked.
            partner = self.db.execute(
                "SELECT le.origin, le.event_type, le.trade_date, le.quantity, "
                "f.filename FROM ledger_events le LEFT JOIN import_files f ON f.id = le.import_file_id "
                "WHERE le.id = ?",
                (diff.conflicting_event_id,),
            ).fetchone()
            # A duplicate then, a conflict now (or a conflict with another row): it only replaces a row
            # that was not beside it when the import finished, and never when the user had chosen to
            # keep both. The partner is beside the row if it is, or is the same row as, one that was.
            kept = action == "keep_both" or bool(
                c.beside.get(original, frozenset())
                & {partner["origin"], *self._same.get(partner["origin"], ())}
            )
            action = "keep_both" if kept else "replace_existing"
            self.revised.append((c.seq, original, action, partner["origin"]))
            pending.append(
                (
                    original,
                    action,
                    lambda _left, event=diff.event, partner=partner, kept=kept: _conflict_decision(
                        c, file_row["filename"], parsed, event, partner, kept_both=kept
                    ),
                    (diff.row_index,),
                    [int(diff.conflicting_event_id)] if kept else [],
                )
            )
            resolutions[diff.row_index] = action
        # A group that was never asked, or no longer needs an answer, keeps its rows ("add"). What was
        # done is told for each kind of row (credits and sales are not one number of units).
        for g in preview.depository_groups:
            if g.needs_answer and g.group_key not in c.answers:
                by_kind: dict[str, list[int]] = defaultdict(list)
                for i in g.row_indices:
                    by_kind[question_kind_for(parsed.events[i])].append(i)
                for kind, rows in sorted(by_kind.items()):
                    pending.append(
                        (
                            g.group_key,
                            "add",
                            lambda left, name=g.instrument_name, kind=kind: _group_decision(
                                c, file_row["filename"], name, left, kind
                            ),
                            tuple(rows),
                            [],
                        )
                    )
        answers = {g.group_key: c.answers.get(g.group_key, "add") for g in preview.depository_groups}
        try:
            with write_tx(self.db):
                outcome = _import_transaction(
                    self.db,
                    preview,
                    now=self.now,
                    pan_confirmations=c.confirmations,
                    include_conflicts=False,
                    resolutions=resolutions,
                    group_answers=answers,
                    account_overrides=c.account_ids,
                    force_reparse=c.force_reparse,
                    record=False,
                    capture_live=False,
                    asked=frozenset(c.answers),
                    origin_of=lambda row: f"c{c.seq}:{keep[row]}",
                )
        except IngestionError as exc:
            # A file filed to an account chosen after its preview: the preview cannot see that
            # account, so with the other imports gone it can disagree with the commit.
            raise IngestionError(
                f"Import #{c.import_file_id} would have to be imported again for this undo, and it "
                f"can no longer be imported the way it was: {_sentence(exc)} Nothing was changed."
            ) from exc
        for key, answer, decision, rows, others in pending:
            made = [outcome.inserted_event_ids[i] for i in rows if i in outcome.inserted_event_ids]
            self._decided.append((c.import_file_id, key, decision, made, others))
            self.defaults.append((c.seq, key, answer))

    def finish(self) -> None:
        """Keep the decisions that still stand once every commit and action has been replayed.

        Units added for a credit can be explained by trades of a later file, or deleted by the user,
        and a row kept beside another can be gone: then there is nothing to say about it.
        """
        pending = [d for d in self._decided if d[3] or d[4]]
        if not pending:
            return
        matches = capture_live_state(self.db, sorted(self.scope), as_of=today_ist()).matches
        for file_id, key, make, made, beside in pending:
            active = [e for e in made if _is_active(self.db, e)]
            left = sum(
                (
                    abs(Decimal(self.db.execute("SELECT quantity FROM ledger_events WHERE id = ?", (e,)).fetchone()[0]))
                    - (matches[e].settled if e in matches else Decimal("0"))
                    for e in active
                ),
                Decimal("0"),
            )
            decision = make(left)
            # A row kept beside another stands while that one is held (or is the row the user made of
            # it by an edit); it is held only because of the choice, even if the user has deleted the
            # new row since.
            if (decision.kind not in ("kept_both", "replaced") and left <= 0) or not all(
                _stands(self.db, e) for e in beside
            ):
                continue
            self.unasked.append((file_id, key))
            self.decisions.append(decision)

    def _act(self, a: _StoredAction) -> None:
        """Do again what the user did, on the row that is the same row here. Without one: nothing."""
        self._restore_accounts(a.account_states)
        try:
            if a.kind == "remove":
                # The ignore list is the commits' to set (each carries the list it saw).
                remove_instrument_events(
                    self.db,
                    a.instrument_id,
                    pan=a.args["pan"],
                    ignore_future_imports=False,
                    clear_snapshots=bool(a.args["clear_snapshots"]),
                    record=False,
                )
            elif a.kind == "add":
                _insert_row_copy(
                    self.db,
                    {**a.row, "origin": a.origin},
                    related_event_id=None,
                    detail=_detail_dict(a.row["detail"]),
                    import_file_id=None,
                )
            elif (found := self._resolve(a.origin)) is not None:
                if a.kind == "delete":
                    delete_events(
                        self.db, [found], reason=a.args["reason"], confirm_shortfall=True, record=False
                    )
                else:
                    edit_event(
                        self.db, found, **a.args, confirm_shortfall=True, origin=f"e{a.seq}"
                    )
        except (ValueError, KeyError, TypeError) as exc:
            raise IngestionError(
                "A change made to the ledger earlier can't be made again for this undo: "
                f"{_sentence(exc)} Nothing was changed."
            ) from exc

    def _restore_accounts(self, states: dict[int, tuple[str | None, str, int | None]]) -> None:
        """The accounts as they were when a file was imported or the user did something (PAN, active
        or superseded): which rows are beside which was decided then, and a PAN the user has moved an
        account to since, or an account retired, is no reason for another answer."""
        for account_id, (pan, status, superseded_by) in states.items():
            self.db.execute(
                "UPDATE accounts SET owner_pan = ?, status = ?, superseded_by = ? WHERE id = ?",
                (pan, status, superseded_by, account_id),
            )

    def _answered_row(self, saved: str | None, clashing: tuple[int, ...]) -> int | None:
        """Which of the clashing rows an answer was about: the row itself, else one that is the same."""
        if saved is None:
            return None
        origins = {
            e: self.db.execute("SELECT origin FROM ledger_events WHERE id = ?", (e,)).fetchone()[0]
            for e in clashing
        }
        for wanted in ({saved}, set(self._same.get(saved, ()))):
            for e, origin in origins.items():
                if origin in wanted:
                    return e
        return None

    def _resolve(self, origin: str | None) -> int | None:
        """The active row of the replay that has this origin, or is recorded as the same row.

        A row made by an edit that was not done again here (its own row was not there) is looked
        for as the row the edit started from, and so on back. A row that replaced another file's
        row is not that row: a change made on it goes with its file, and nothing is found.
        """
        seen: set[str] = set()
        while origin is not None and origin not in seen:
            seen.add(origin)
            for same in (origin, *(o for o in self._same.get(origin, ()) if o != origin)):
                row = self.db.execute(
                    "SELECT le.id FROM ledger_events le WHERE le.origin = ? AND NOT EXISTS ("
                    "SELECT 1 FROM ledger_events r "
                    "WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id) ORDER BY le.id",
                    (same,),
                ).fetchone()
                if row is not None:
                    return int(row[0])
            if not origin.startswith("e") or self.db.execute(
                "SELECT 1 FROM ledger_events WHERE origin = ?", (origin,)
            ).fetchone():
                return None  # not an edit, or an edit that was done here and is not active now
            origin = self._edited_from.get(int(origin[1:]))
        return None


def _save_answers(conn: sqlite3.Connection, revised: list[tuple[int, str, str, str]]) -> None:
    """Keep what an undo answered where nobody was asked, with the commit it is about.

    The user was told; a later undo must not answer the same row another way because the rows it
    clashes with are others by then. The commit's checksums are made again.
    """
    for seq in sorted({r[0] for r in revised}):
        row = conn.execute(
            "SELECT import_file_id, instruments, content FROM import_commits WHERE seq = ?", (seq,)
        ).fetchone()
        content = json.loads(row["content"])
        for _, original, action, partner in (r for r in revised if r[0] == seq):
            content["resolutions"][original] = action
            content["partners"][original] = partner
        text = json.dumps(content)
        sha = content_checksum(text)
        conn.execute(
            "UPDATE import_commits SET content = ?, content_sha = ?, checksum = ? WHERE seq = ?",
            (text, sha, commit_checksum(seq, int(row["import_file_id"]), row["instruments"], sha), seq),
        )


def _apply_replay(
    conn: sqlite3.Connection,
    replay: _Replay,
    scope: list[int],
    now: str,
) -> tuple[int, int]:
    """Make the live ledger hold what the replay holds, by appending. Returns (reversed, restored).

    Rows that are the same (same file and values) stay untouched. A live row the replay does not
    have is reversed; a replay row the ledger does not have is appended under the file that owns
    it. Id order decides the order of same-day rows, so a day whose rows would end up in a
    different order is reversed and appended again from its first row that is out of place.
    """
    target = replay.target
    rows = sorted(
        (
            r
            for part in _chunks(scope)
            for r in conn.execute(
                f"SELECT * FROM ledger_events WHERE instrument_id IN ({','.join('?' * len(part))})",
                part,
            )
        ),
        key=lambda r: r["id"],
    )
    by_id = {int(r["id"]): r for r in rows}
    # A delete or edit made before its file was last committed no longer suppresses that file's row
    # (see `_user_suppressed_events_for_dedup`), so it cannot stand in for the replay's own.
    floors: dict[int, int] = {}
    released: dict[int, set[int]] = {}
    for f in conn.execute("SELECT id, summary FROM import_files"):
        summary = _detail_dict(f["summary"])
        floors[int(f["id"])] = int(summary.get("ledger_id_floor") or 0)
        released[int(f["id"])] = {int(i) for i in summary.get("ledger_released", ())}
    live = [
        (r, rev)
        for r, rev in _kept_rows(rows)
        if rev is None
        or (
            int(r["id"]) > floors.get(r["import_file_id"], 0)
            and int(r["id"]) not in released.get(r["import_file_id"], ())
        )
    ]
    wanted = _kept_rows(replay.db.execute("SELECT * FROM ledger_events ORDER BY id"))

    spare: dict[tuple[object, ...], deque[tuple[sqlite3.Row, sqlite3.Row | None]]] = defaultdict(deque)
    for r, rev in live:
        spare[_signature(r, rev)].append((r, rev))
    same: dict[int, int] = {}  # replay row id -> live row id
    for r, rev in wanted:
        queue = spare.get(_signature(r, rev))
        if queue:
            same[int(r["id"])] = int(queue.popleft()[0]["id"])

    # A row the user deleted or edited, of a file that stays, that the replay does not have: the
    # file is not importing that row any more, so what the user did to it is about nothing.
    for queue in spare.values():
        for r, rev in queue:
            if rev is not None and r["import_file_id"] not in (None, target):
                file_id = int(r["import_file_id"])
                released[file_id].add(int(r["id"]))
                summary = _detail_dict(
                    conn.execute("SELECT summary FROM import_files WHERE id = ?", (file_id,)).fetchone()[0]
                )
                summary["ledger_released"] = sorted(released[file_id])
                conn.execute(
                    "UPDATE import_files SET summary = ? WHERE id = ?", (json.dumps(summary), file_id)
                )

    by_day: dict[tuple[int, str], list[int]] = defaultdict(list)
    for r, rev in wanted:
        if rev is None:
            by_day[(int(r["instrument_id"]), r["trade_date"])].append(int(r["id"]))
    moved: set[int] = set()  # replay rows whose live twin is in the wrong place
    for ids in by_day.values():
        last, in_place = 0, True
        for sid in ids:
            lid = same.get(sid)
            if in_place and lid is not None and lid > last:
                last = lid
                continue
            in_place = False
            if lid is not None:
                moved.add(sid)
    stale = [(r, "import_undone") for queue in spare.values() for r, rev in queue if rev is None]
    stale += [(by_id[same[sid]], "reordered") for sid in moved]

    reversed_count = 0
    for r, reason in stale:
        key = hashlib.sha256(f"REVERSAL|{r['id']}|UNDO|{target}".encode()).hexdigest()[:32]
        conn.execute(
            """
            INSERT INTO ledger_events (
                event_type, account_id, instrument_id, trade_date, settle_date, quantity, price,
                amount, fees, currency, related_event_id, source_kind, import_file_id, dedup_key,
                occurrence_index, detail, created_at
            ) VALUES ('REVERSAL', ?, ?, ?, ?, ?, ?, ?, '0', ?, ?, 'reversal', ?, ?, 0, ?, ?)
            """,
            (
                r["account_id"], r["instrument_id"], r["trade_date"], r["settle_date"],
                r["quantity"], r["price"], r["amount"], r["currency"], r["id"],
                r["import_file_id"], key,
                json.dumps(
                    {
                        "reversed_event_id": r["id"],
                        "reason": reason,
                        "undone_import_file_id": target,
                    }
                ),
                now,
            ),
        )
        reversed_count += r["import_file_id"] == target

    restored = 0
    live_id = {sid: lid for sid, lid in same.items() if sid not in moved}
    for r, rev in wanted:
        sid = int(r["id"])
        if sid in live_id:
            continue
        detail = _detail_dict(r["detail"])
        if "edited_from_event_id" in detail:
            detail["edited_from_event_id"] = live_id[detail["edited_from_event_id"]]
        related = live_id.get(r["related_event_id"]) if r["related_event_id"] is not None else None
        live_id[sid] = new_id = _insert_row_copy(
            conn, r, related_event_id=related, detail=detail, created_at=now
        )
        if rev is not None:
            _insert_row_copy(
                conn,
                rev,
                related_event_id=new_id,
                detail={**_detail_dict(rev["detail"]), "reversed_event_id": new_id},
                created_at=now,
            )
        elif sid not in moved:
            restored += 1

    for part in _chunks(scope):
        conn.execute(
            f"DELETE FROM statement_snapshots WHERE instrument_id IN ({','.join('?' * len(part))})",
            part,
        )
    for s in replay.db.execute("SELECT * FROM statement_snapshots ORDER BY id"):
        conn.execute(
            """
            INSERT INTO statement_snapshots (
                import_file_id, account_id, instrument_id, as_of, reported_units, reported_value,
                source_kind
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                s["import_file_id"], s["account_id"], s["instrument_id"], s["as_of"],
                s["reported_units"], s["reported_value"], s["source_kind"],
            ),
        )
    # Account lists are account-level facts, not instrument-level: refresh only the undone file
    # and the commits that were replayed for it; other files keep their rows.
    account_list_files = getattr(replay, "account_list_files", None)
    if account_list_files:
        for part in _chunks(sorted(account_list_files)):
            marks = ",".join("?" * len(part))
            conn.execute(f"DELETE FROM statement_account_lists WHERE import_file_id IN ({marks})", part)
            for r in replay.db.execute(
                f"""
                SELECT l.account_id, l.as_of, l.complete, l.source_kind, l.import_file_id
                FROM statement_account_lists l
                JOIN import_files f ON f.id = l.import_file_id
                WHERE f.status = 'committed' AND l.import_file_id IN ({marks})
                ORDER BY l.id
                """,
                part,
            ):
                conn.execute(
                    """
                    INSERT INTO statement_account_lists (
                        import_file_id, account_id, as_of, complete, source_kind
                    ) VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(import_file_id, account_id, as_of) DO UPDATE SET
                        complete = excluded.complete, source_kind = excluded.source_kind
                    """,
                    (
                        r["import_file_id"], r["account_id"], r["as_of"], r["complete"],
                        r["source_kind"],
                    ),
                )
    return reversed_count, restored


def _no_copy_message(conn: sqlite3.Connection, file_id: int, *, shared_with: int | None = None) -> str:
    """Why an import with no saved copy of what it contained blocks an undo."""
    summary = conn.execute("SELECT summary FROM import_files WHERE id = ?", (file_id,)).fetchone()[0]
    demo = bool(_detail_dict(summary).get("demo"))
    if shared_with is None:
        if demo:
            return "Demo data can't be undone. Nothing was changed."
        return (
            "This import was saved before Chavanni kept a copy of what each import contained, "
            "so it can't be undone safely. Nothing was changed."
        )
    if demo:
        return (
            "This import shares an instrument with demo data, and demo data can't be undone, so "
            "this undo can't be done safely. Nothing was changed."
        )
    return (
        "Another import that shares an instrument with this one was saved before "
        "Chavanni kept a copy of what each import contained, so this undo can't be "
        "done safely. Nothing was changed."
    )


class _SnapshotMoved(Exception):
    """The ledger changed while an undo was replayed on a read snapshot: it must be done again."""


@contextmanager
def _read_then_write_tx(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """A transaction that reads first and takes the write lock at its first write.

    The replay of an undo can take seconds and needs no lock: it only reads. If another writer
    committed meanwhile, the first write of the undo is refused (SQLite will not move a read
    snapshot to a newer ledger) and the undo is done again under `write_tx`.
    """
    conn.execute("BEGIN")
    try:
        yield conn
    except sqlite3.OperationalError as exc:
        conn.execute("ROLLBACK")
        if "locked" in str(exc) or "busy" in str(exc).lower():
            raise _SnapshotMoved from exc
        raise
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")


def reverse_import(conn: sqlite3.Connection, import_file_id: int) -> ReverseImportResult:
    """Undo an import: the ledger ends up as if the file had never been imported.

    The replay (seconds, for a big instrument) runs on a read snapshot, so other writers are not
    held up by it; the write lock is taken only to append the result. If the ledger changed
    meanwhile, the whole undo is done again under the write lock.
    """
    try:
        return _reverse_import(conn, import_file_id, _read_then_write_tx)
    except _SnapshotMoved:
        return _reverse_import(conn, import_file_id, write_tx)


def _reverse_import(
    conn: sqlite3.Connection, import_file_id: int, tx: Any
) -> ReverseImportResult:
    """Undo an import in one transaction: the ledger ends up as if the file had never been imported.

    The imports that are still committed, and the user's manual entries, edits and deletes, are
    run again on a scratch copy for the instruments the file touches, and the live ledger is
    brought to that result by appending reversals and rows (it is never updated or deleted from).
    An import saved before Chavanni kept what each import contained is refused. Undoing an undone
    import writes nothing.
    """
    now = datetime.now(UTC).isoformat()
    with tx(conn):
        file_row = conn.execute(
            "SELECT status FROM import_files WHERE id = ?", (import_file_id,)
        ).fetchone()
        if file_row is None or file_row["status"] == "reversed":
            return ReverseImportResult(import_file_id=import_file_id, reversed_events=0, restored_events=0)
        _check_saved_records(conn)
        commits = conn.execute(
            """
            SELECT c.seq, c.import_file_id, c.instruments, c.content_sha
            FROM import_commits c JOIN import_files f ON f.id = c.import_file_id
            WHERE f.status = 'committed' ORDER BY c.seq
            """
        ).fetchall()
        own = [c for c in commits if c["import_file_id"] == import_file_id]
        if not own:
            raise IngestionError(_no_copy_message(conn, import_file_id))
        touches = {int(c["seq"]): _stored_instruments(c) for c in commits}
        scope = {i for c in own for i in touches[int(c["seq"])]}
        scope |= {
            int(r[0])
            for q in (
                "SELECT DISTINCT instrument_id FROM ledger_events WHERE import_file_id = ?",
                "SELECT DISTINCT instrument_id FROM statement_snapshots WHERE import_file_id = ?",
                "SELECT DISTINCT le.instrument_id FROM ledger_events le "
                "JOIN statement_account_lists l ON l.account_id = le.account_id "
                "WHERE l.import_file_id = ?",
                "SELECT DISTINCT s.instrument_id FROM statement_snapshots s "
                "JOIN statement_account_lists l ON l.account_id = s.account_id "
                "WHERE l.import_file_id = ?",
            )
            for r in conn.execute(q, (import_file_id,))
        }
        ids = sorted(scope)
        saved = {int(c["import_file_id"]) for c in commits}
        # A file with no rows at all (every row was a duplicate) is on no instrument to look at,
        # so one that has lost its saved copy is found here.
        for r in conn.execute(
            """
            SELECT f.id FROM import_files f
            WHERE f.status = 'committed'
              AND NOT EXISTS (SELECT 1 FROM import_commits c WHERE c.import_file_id = f.id)
              AND NOT EXISTS (SELECT 1 FROM ledger_events e WHERE e.import_file_id = f.id)
              AND NOT EXISTS (SELECT 1 FROM statement_snapshots s WHERE s.import_file_id = f.id)
              AND COALESCE(json_extract(f.summary, '$.demo'), 0) = 0
            """
        ):
            raise IngestionError(
                f"Import #{r[0]} has no saved copy of what it contained, so no undo can be done "
                "safely. Nothing was changed."
            )
        for part in _chunks(ids):
            marks = ",".join("?" * len(part))
            for r in conn.execute(
                f"""
                SELECT DISTINCT x.import_file_id FROM (
                    SELECT import_file_id, instrument_id FROM ledger_events
                    UNION ALL SELECT import_file_id, instrument_id FROM statement_snapshots
                ) x JOIN import_files f ON f.id = x.import_file_id
                WHERE x.instrument_id IN ({marks}) AND f.status = 'committed'
                """,
                part,
            ):
                if int(r[0]) not in saved:
                    raise IngestionError(_no_copy_message(conn, int(r[0]), shared_with=import_file_id))
        others = [
            _load_commit(conn, c)
            for c in commits
            if c["import_file_id"] != import_file_id and scope & touches[int(c["seq"])]
        ]
        actions = _load_actions(conn, ids)
        # A row with no origin was written before Chavanni kept where rows came from.
        for part in _chunks(ids):
            if conn.execute(
                "SELECT 1 FROM ledger_events WHERE origin IS NULL AND event_type != 'REVERSAL' "
                f"AND instrument_id IN ({','.join('?' * len(part))}) LIMIT 1",
                part,
            ).fetchone():
                raise IngestionError(
                    "A row on one of this import's instruments was entered before Chavanni kept a "
                    "copy of what you did, so this undo can't be done safely. Nothing was changed."
                )
        replay = _Replay(conn, import_file_id, ids, now)
        try:
            replay.run(others, actions)
            replay.account_list_files = {import_file_id} | {
                c["import_file_id"] for c in commits if c["import_file_id"] != import_file_id
                and scope & touches[int(c["seq"])]
            }
            reversed_count, restored = _apply_replay(conn, replay, ids, now)
            _save_answers(conn, replay.revised)
        finally:
            replay.db.close()
        conn.execute("DELETE FROM import_commits WHERE import_file_id = ?", (import_file_id,))
        forget_saved(conn, commits_scope(import_file_id))
        conn.execute("UPDATE import_files SET status = 'reversed' WHERE id = ?", (import_file_id,))
    return ReverseImportResult(
        import_file_id=import_file_id,
        reversed_events=reversed_count,
        restored_events=restored,
        decisions=tuple(replay.decisions),
    )
