"""Two-step preview/commit ingestion pipeline and import reversal."""

from __future__ import annotations

import dataclasses
import hashlib
import itertools
import json
import re
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

from chavanni.core.clock import today_ist
from chavanni.core.config import Config
from chavanni.core.db.connect import write_tx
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
)
from chavanni.core.ingest.parsers.cas_pdf import normalize_folio, parse_cas_pdf
from chavanni.core.ingest.parsers.cdsl_dpc9 import parse_cdsl_csv, parse_cdsl_dpc9
from chavanni.core.ingest.parsers.chavanni_csv import parse_chavanni_csv
from chavanni.core.ingest.parsers.zerodha import parse_zerodha_tradebook
from chavanni.core.ledger.models import Account
from chavanni.core.ledger.mutations import list_ignored_instruments, match_ignored_instrument
from chavanni.core.ledger.settlement import (
    DEPOSITORY_ACCOUNT_KINDS,
    DEPOSITORY_TXN_KEY,
    USER_ADDED_KEY,
    is_depository_row,
)
from chavanni.core.log_redaction import redact_pans
from chavanni.core.secrets import get_secret, list_secret_names, mask_pan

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

    if acc.kind == "mf_folio":
        base, suf = _split_folio(acc.external_id)
        amc_tok = _amc_first_token(acc.institution)
        candidates = conn.execute(
            "SELECT * FROM accounts WHERE kind = 'mf_folio' AND status = 'active'"
        ).fetchall()
        generic_amcs = {"mutual fund", "unknown", ""}
        is_acc_generic = acc.institution.strip().lower() in generic_amcs
        for cand in candidates:
            cand_base, cand_suf = _split_folio(cand["external_id"])
            cand_tok = _amc_first_token(cand["institution"])
            is_cand_generic = cand["institution"].strip().lower() in generic_amcs
            if acc.detected_pan and cand["owner_pan"] and acc.detected_pan != cand["owner_pan"]:
                if acc.holding_pattern != "joint":
                    continue
            if not base or cand_base != base:
                continue
            if suf and cand_suf and suf != cand_suf:
                continue
            if is_acc_generic or is_cand_generic:
                return cand
            if amc_tok and cand_tok == amc_tok:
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


def _find_other_pan_history_account(
    conn: sqlite3.Connection,
    pan: str,
    instrument_id: int,
    exclude_account_id: int | None,
    inst_kind: str,
) -> sqlite3.Row | None:
    allowed_kinds = ("mf_folio", "demat", "broker") if inst_kind == "mutual_fund" else ("demat", "broker")
    placeholders = ",".join("?" for _ in allowed_kinds)
    params: list[object] = [pan, instrument_id, *allowed_kinds]
    excl_sql = ""
    if exclude_account_id is not None:
        excl_sql = "AND a.id != ?"
        params.append(exclude_account_id)
    return conn.execute(
        f"""
        SELECT a.id, a.institution, a.external_id
        FROM ledger_events le
        JOIN accounts a ON a.id = le.account_id
        WHERE a.owner_pan = ? AND a.status = 'active'
          AND le.instrument_id = ?
          AND le.event_type != 'REVERSAL'
          AND a.kind IN ({placeholders})
          {excl_sql}
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        ORDER BY CASE WHEN a.institution = 'Zerodha' THEN 0 WHEN a.kind = 'mf_folio' THEN 0 ELSE 1 END, a.id ASC
        LIMIT 1
        """,
        tuple(params),
    ).fetchone()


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
    """Original events edited or deleted during their import's current commit."""
    return conn.execute(
        """
        SELECT le.id, le.import_file_id FROM ledger_events le
        JOIN import_files f ON f.id = le.import_file_id
        WHERE le.source_kind = ? AND le.account_id = ? AND le.dedup_key = ?
          AND le.event_type != 'REVERSAL' AND f.status = 'committed'
          AND le.id > json_extract(f.summary, '$.ledger_id_floor')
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


def _find_same_day_conflict(
    conn: sqlite3.Connection,
    account_id: int,
    instrument_id: int,
    ev,
) -> sqlite3.Row | None:
    incoming_trade_id = str(ev.detail.get("trade_id") or "").strip()
    same_day_rows = conn.execute(
        """
        SELECT le.id, le.quantity, le.amount, le.detail FROM ledger_events le
        WHERE le.account_id = ? AND le.instrument_id = ?
          AND le.trade_date = ? AND le.event_type = ?
          AND le.dedup_key != ?
          AND le.event_type != 'REVERSAL'
          AND COALESCE(json_extract(le.detail, '$.cdsl_depository_txn'), 0) = 0
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        ORDER BY COALESCE(json_extract(le.detail, '$.restored_root'), le.id),
                 COALESCE(json_extract(le.detail, '$.restored_commit'), 0),
                 COALESCE(json_extract(le.detail, '$.restored_row_index'), 0), le.id
        """,
        (account_id, instrument_id, ev.trade_date.isoformat(), ev.event_type, ev.dedup_key),
    ).fetchall()
    for srow in same_day_rows:
        try:
            sdetail = json.loads(srow["detail"] or "{}")
        except json.JSONDecodeError:
            sdetail = {}
        existing_trade_id = str(sdetail.get("trade_id") or "").strip()
        if incoming_trade_id and existing_trade_id and incoming_trade_id != existing_trade_id:
            continue
        return srow
    return None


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
    file_sha = hashlib.sha256(raw_bytes).hexdigest()
    parsed = detect_and_parse(raw_bytes, filename, password=password, source_kind=source_kind)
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
    unconfirmed: list[UnconfirmedAccount] = []
    existing_acc_ids: dict[str, int] = {}
    account_identities: dict[str, tuple[str, str, str]] = {}
    effective_pan_by_key: dict[str, str | None] = {}
    secondary_joint_keys: set[str] = set()

    for acc in parsed.accounts:
        row = _find_existing_account(conn, acc)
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

        confirmed_pan = confirmations.get(acc.account_key)
        if (
            existing_pan is not None
            and not (
                acc.external_id == "ZERODHA-PRIMARY"
                and confirmed_pan is not None
                and confirmed_pan != existing_pan
            )
        ):
            effective_pan_by_key[acc.account_key] = existing_pan
        else:
            effective_pan_by_key[acc.account_key] = (
                confirmed_pan or acc.detected_pan or existing_pan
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
                "Link this Zerodha import to the existing Demat account or reverse the Demat opening-lot import to avoid double-counting shares."
            )

    diff_events: list[DiffEvent] = []
    incoming_rows: list[IncomingRow] = []
    # With one PAN in the database a file whose owner is not yet confirmed is matched as that PAN's;
    # the commit repeats the matching with the PAN the user confirms.
    known_pans = [r["pan"] for r in conn.execute("SELECT pan FROM pans")]
    assumed_pan = known_pans[0] if len(known_pans) == 1 else None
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
                reason = f"Matches existing ledger event #{active_matches[ev.occurrence_index]['id']}"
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
        if status == "new" and is_opening_only and inst_row is not None:
            inst_id = int(inst_row["id"])
            if acc_id is not None and _has_active_history(conn, acc_id, inst_id):
                status = "duplicate"
                reason = "Account already has ledger history (closing balance saved for Reconcile only)"
            elif eff_pan:
                other_acc = _find_other_pan_history_account(
                    conn, eff_pan, inst_id, acc_id, inst.kind
                )
                if other_acc is not None:
                    status = "duplicate"
                    other_lbl = f"{other_acc['institution']} · {other_acc['external_id']}"
                    reason = (
                        f"PAN already has ledger history in {other_lbl} "
                        "(closing balance saved for Reconcile only)"
                    )

        if (
            status == "new"
            and acc_id is not None
            and inst_row is not None
            and not ev.detail.get("cdsl_depository_txn")
        ):
            srow = _find_same_day_conflict(conn, acc_id, int(inst_row["id"]), ev)
            if srow is not None:
                status = "conflict"
                conflicting_id = int(srow["id"])
                reason = (
                    f"Same-day {ev.event_type} exists (#{srow['id']}: "
                    f"{srow['quantity']} units, ₹{srow['amount']})"
                )

        # Depository rows are settled against broker trades by the settlement rule, not matched
        # row by row here (issue #14).
        if (
            status == "new"
            and eff_pan
            and inst_row is not None
            and not is_opening_only
            and not ev.detail.get("cdsl_depository_txn")
        ):
            ev_is_acq = ev.event_type in ACQUISITION_TYPES
            ev_is_disp = ev.event_type in DISPOSAL_TYPES
            if ev_is_acq or ev_is_disp:
                d_lo = (ev.trade_date - timedelta(days=2)).isoformat()
                d_hi = (ev.trade_date + timedelta(days=2)).isoformat()
                target_types = ACQUISITION_TYPES if ev_is_acq else DISPOSAL_TYPES
                placeholders = ",".join("?" for _ in target_types)
                excl_sql = "AND le.account_id != ?" if acc_id is not None else ""
                params: list[object] = [
                    eff_pan,
                    int(inst_row["id"]),
                    d_lo,
                    d_hi,
                    *sorted(target_types),
                ]
                if acc_id is not None:
                    params.append(acc_id)
                cross_rows = conn.execute(
                    f"""
                    SELECT le.id, le.trade_date, le.event_type, le.quantity, le.amount,
                           a.institution, a.external_id,
                           json_extract(le.detail, '$.cdsl_depository_txn') AS depository_txn
                    FROM ledger_events le
                    JOIN accounts a ON a.id = le.account_id
                    WHERE a.owner_pan = ? AND a.status = 'active'
                      AND le.instrument_id = ?
                      AND le.trade_date BETWEEN ? AND ?
                      AND le.event_type IN ({placeholders})
                      {excl_sql}
                      AND NOT EXISTS (
                          SELECT 1 FROM ledger_events rev
                          WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
                      )
                    ORDER BY COALESCE(json_extract(le.detail, '$.restored_root'), le.id),
                             COALESCE(json_extract(le.detail, '$.restored_commit'), 0),
                             COALESCE(json_extract(le.detail, '$.restored_row_index'), 0), le.id
                    """,
                    tuple(params),
                ).fetchall()
                for crow in cross_rows:
                    if crow["depository_txn"]:
                        continue  # settled by the depository rule, not a row-by-row conflict
                    cqty = abs(Decimal(crow["quantity"]))
                    camt = abs(Decimal(crow["amount"]))
                    if cqty != abs(ev.quantity):
                        continue
                    amt_close = (
                        abs(camt - abs(ev.amount)) <= Decimal("1.00")
                        or camt == Decimal("0")
                        or abs(ev.amount) == Decimal("0")
                    )
                    if not amt_close:
                        continue
                    status = "conflict"
                    conflicting_id = int(crow["id"])
                    other_lbl = f"{crow['institution']} · {crow['external_id']}"
                    reason = (
                        f"Cross-source match in {other_lbl} (#{crow['id']} on {crow['trade_date']}: "
                        f"{crow['quantity']} units, ₹{crow['amount']})"
                    )
                    break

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
                record_duplicate=status == "duplicate",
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
        raw_bytes,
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
    raw_bytes: bytes,
    *,
    answer: str,
    pan_confirmations: Mapping[str, str],
    force_reparse: bool,
    pre_live_override: LiveState | None = None,
    snapshot_as_of: date | None = None,
) -> _RunOutcome:
    sp = f"chavanni_preview_{answer}"
    conn.execute(f"SAVEPOINT {sp}")
    try:
        outcome = _import_transaction(
            conn,
            preview_stub,
            raw_bytes,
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
    except BaseException:
        conn.execute(f"ROLLBACK TO {sp}")
        conn.execute(f"RELEASE {sp}")
        raise
    else:
        conn.execute(f"ROLLBACK TO {sp}")
        conn.execute(f"RELEASE {sp}")
        return outcome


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
    raw_bytes: bytes,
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
) -> tuple[list[SettledDepositoryRow], list[DepositoryGroupPreview], list[DiffEvent]]:
    """Run the real import transaction (add, then skip) inside savepoints and roll back."""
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
        baseline_live: LiveState | None = None
        baseline_snapshots: dict[str, GroupSnapshot] = {}
        if potential:
            baseline = capture_state(conn, potential, sorted(relevant_ids), as_of=as_of)
            baseline_live = baseline.live
            baseline_snapshots = baseline.snapshots
        add_out = _dry_run_import(
            conn,
            stub,
            raw_bytes,
            answer="add",
            pan_confirmations=dry_confirmations,
            force_reparse=force_reparse,
            pre_live_override=baseline_live,
            snapshot_as_of=as_of,
        )
        if potential or add_out.groups:
            skip_out = _dry_run_import(
                conn,
                stub,
                raw_bytes,
                answer="skip",
                pan_confirmations=dry_confirmations,
                force_reparse=force_reparse,
                pre_live_override=baseline_live,
                snapshot_as_of=as_of,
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
                reason = group_reason(ginfo.instrument_name, qkind, add_change - skip_change)
            else:
                qkind = None
                reason = ""
                # A group without a question always stores all its rows.
                skip_ids = all_indices
                skip_snap = add_snap
                skip_change = add_change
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
                row_reason = f"Settles existing broker trades: {alloc_text}. No units are added."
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


def _upsert_account(
    conn: sqlite3.Connection,
    acc: ParsedAccount,
    confirmed_pan: str | None,
    now: str,
) -> int:
    row = _find_existing_account(conn, acc)
    if row is not None:
        if (
            acc.external_id == "ZERODHA-PRIMARY"
            and confirmed_pan
            and row["owner_pan"]
            and row["owner_pan"] != confirmed_pan
        ):
            disambig_ext = f"ZERODHA-{confirmed_pan[-4:]}"
            disambig_acc = ParsedAccount(
                account_key=f"demat:Zerodha:{disambig_ext}",
                kind=acc.kind,
                institution=acc.institution,
                external_id=disambig_ext,
                detected_pan=confirmed_pan,
                holding_pattern=acc.holding_pattern,
                holder_names=acc.holder_names,
                coverage_start=acc.coverage_start,
                coverage_end=acc.coverage_end,
            )
            return _upsert_account(conn, disambig_acc, confirmed_pan, now)

        acc_id = int(row["id"])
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


def _ledger_id_floor(conn: sqlite3.Connection, existing_imp: sqlite3.Row | None) -> int:
    """Last ledger id before the current commit of a file."""
    if existing_imp is not None and existing_imp["status"] == "committed":
        return int(json.loads(existing_imp["summary"])["ledger_id_floor"])
    return int(conn.execute("SELECT COALESCE(MAX(id), 0) FROM ledger_events").fetchone()[0])


def _commit_seq(conn: sqlite3.Connection) -> int:
    """Place of a file's current commit among all commits. A file imported again goes last."""
    return int(
        conn.execute(
            "SELECT COALESCE(MAX(COALESCE(json_extract(summary, '$.commit_seq'), id)), 0) + 1 "
            "FROM import_files"
        ).fetchone()[0]
    )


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
            import_file_id, dedup_key, occurrence_index, detail, created_at
        ) VALUES (
            :event_type, :account_id, :instrument_id, :trade_date, :settle_date,
            :quantity, :price, :amount, :fees, :currency, :source_kind,
            :import_file_id, :dedup_key, :occurrence_index, :detail, :created_at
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
        },
    )
    return int(cur.lastrowid)


def _link_replacement(detail: Mapping[str, object], replaced_event_id: int | None) -> dict[str, object]:
    """Detail for an inserted row; records which event it replaced via `replace_existing`."""
    if replaced_event_id is None:
        return dict(detail)
    return {**detail, "replaces_event_id": replaced_event_id}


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
            raw_bytes,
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
    raw_bytes: bytes,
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
) -> _RunOutcome:
    """Write one import inside the caller's transaction and run group snapshot validation."""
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

    # Ledger rows of this file's current commit all have ids above `ledger_id_floor`, so
    # undo can tell them from rows of an earlier, already undone commit of the same file.
    # A forced re-parse of a still-committed file continues that commit and keeps it.
    summary: dict[str, object] = {"warnings": preview.warnings}
    summary["ledger_id_floor"] = _ledger_id_floor(conn, existing_imp)
    summary["commit_seq"] = _commit_seq(conn)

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

    instrument_ids: dict[str, int] = {}
    for inst_key, inst in preview.instruments.items():
        instrument_ids[inst_key] = _upsert_instrument(conn, inst)

    reversed_demat_pairs: set[tuple[int, int]] = set()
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

    def _remember_duplicate(diff: DiffEvent, acc_id: int, inst_id: int) -> None:
        ev = diff.event
        key = (preview.source_kind, acc_id, ev.dedup_key)
        matches = _active_events_for_dedup(conn, *key)
        if ev.occurrence_index >= len(matches):
            matches += _user_suppressed_events_for_dedup(conn, *key)
        match = matches[ev.occurrence_index] if ev.occurrence_index < len(matches) else None
        if match is None:
            inst_kind = preview.instruments[ev.instrument_key].kind
            pan = account_pans[ev.account_key]
            if not _is_opening_only(ev.detail) or not (
                _has_active_history(conn, acc_id, inst_id)
                or (pan and _find_other_pan_history_account(conn, pan, inst_id, acc_id, inst_kind))
            ):
                raise IngestionError("Commit refused: a duplicate row changed. Preview the file again.")
        elif match["import_file_id"] in (None, import_file_id):
            return
        conn.execute(
            """
            INSERT OR IGNORE INTO import_duplicate_rows (
                import_file_id, account_id, instrument_id, dedup_key, occurrence_index,
                matched_event_id, row_index, event_data
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                import_file_id, acc_id, inst_id, ev.dedup_key, ev.occurrence_index,
                match["id"] if match is not None else None, diff.row_index,
                json.dumps(_import_event_values(ev, ev.detail)),
            ),
        )

    def _record_duplicate_position(ev: ParsedEvent, acc_id: int) -> None:
        # The source row comes after the latest row written so far. A promoted
        # duplicate uses this position so FIFO sees the surviving file's order.
        conn.execute(
            """
            UPDATE import_duplicate_rows SET after_event_id = (SELECT MAX(id) FROM ledger_events)
            WHERE import_file_id = ? AND account_id = ? AND dedup_key = ?
              AND occurrence_index = ? AND after_event_id IS NULL
            """,
            (import_file_id, acc_id, ev.dedup_key, ev.occurrence_index),
        )

    def _supersede_opening_balances(acc_id: int, inst_id: int) -> None:
        if (acc_id, inst_id) in reversed_demat_pairs:
            return
        reversed_demat_pairs.add((acc_id, inst_id))
        superseded_lots = conn.execute(
            """
            SELECT le.id FROM ledger_events le
            WHERE le.account_id = ? AND le.instrument_id = ?
              AND le.event_type = 'OPENING_LOT'
              AND (
                  json_extract(le.detail, '$.demat_opening_balance') = 1
                  OR json_extract(le.detail, '$.opening_balance_only') = 1
              )
              AND NOT EXISTS (
                  SELECT 1 FROM ledger_events rev
                  WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
              )
            """,
            (acc_id, inst_id),
        ).fetchall()
        for slot in superseded_lots:
            _append_reversal_for_event(
                conn,
                int(slot["id"]),
                import_file_id,
                now,
                {"reason": "superseded_opening_balance"},
            )

    if not dry_run:
        for diff in preview.diff_events:
            if diff.record_duplicate:
                ev = diff.event
                _remember_duplicate(diff, account_ids[ev.account_key], instrument_ids[ev.instrument_key])

    incoming_rows: list[IncomingRow] = []
    conflict_actions = {
        diff.row_index: resolutions.get(diff.row_index, "keep_both" if include_conflicts else "skip")
        for diff in preview.diff_events
        if diff.status == "conflict"
    }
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
    if pre_live_override is not None:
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
            if diff.record_duplicate and not dry_run:
                _record_duplicate_position(diff.event, account_ids[diff.account_key])
            continue
        action = "insert"
        replaced_event_id: int | None = None
        if diff.status == "conflict":
            action = conflict_actions[diff.row_index]
            if action == "add":
                raise IngestionError(
                    f"Row #{diff.row_index} is a conflict: choose skip, keep_both or replace_existing."
                )
            if action == "skip":
                skipped_dups += 1
                continue
            if action == "replace_existing":
                if diff.conflicting_event_id is None:
                    raise IngestionError(
                        f"Conflict row #{diff.row_index} has no conflicting_event_id to replace."
                    )
                if _append_reversal_for_event(
                    conn,
                    diff.conflicting_event_id,
                    import_file_id,
                    now,
                    {"reason": "replace_existing"},
                ):
                    active_count_cache.clear()
                replaced_event_id = int(diff.conflicting_event_id)

        ev = diff.event
        acc_id = account_ids[ev.account_key]
        inst_id = instrument_ids[ev.instrument_key]
        is_opening_only = bool(
            ev.detail.get("opening_balance_only") or ev.detail.get("demat_opening_balance")
        )

        ckey = (preview.source_kind, acc_id, ev.dedup_key)
        held = _occurrences_held(acc_id, ev)
        if action != "keep_both" and ev.occurrence_index < held:
            skipped_dups += 1
            if not dry_run:
                _remember_duplicate(diff, acc_id, inst_id)
                _record_duplicate_position(ev, acc_id)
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
        detail = _link_replacement(ev.detail, replaced_event_id)
        if is_dep and gkey is not None and not dry_run:
            pg = expected_by_current.get(gkey)
            if (
                pg is not None
                and pg.question_kind is not None
                and chosen_answers.get(gkey) == "add"
            ):
                detail[USER_ADDED_KEY] = True
        if not is_opening_only:
            _supersede_opening_balances(acc_id, inst_id)
        eid = _append_import_event(
            conn, import_file_id, preview.source_kind, acc_id, inst_id,
            ev.dedup_key, ev.occurrence_index, _import_event_values(ev, detail), now,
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
        inst_obj = preview.instruments[snap.instrument_key]
        eff_pan = account_pans.get(snap.account_key)

        snap_acc_id = acc_id
        if preview.source_kind != "cdsl_dpc9" and eff_pan and not _has_active_history(conn, acc_id, inst_id):
            allowed_kinds = (
                ("mf_folio", "demat", "broker")
                if inst_obj.kind == "mutual_fund"
                else ("demat", "broker")
            )
            placeholders = ",".join("?" for _ in allowed_kinds)
            primary_matches = conn.execute(
                f"""
                SELECT DISTINCT a.id, a.institution, a.kind
                FROM ledger_events le
                JOIN accounts a ON a.id = le.account_id
                WHERE a.owner_pan = ? AND a.status = 'active' AND a.id != ?
                  AND a.kind IN ({placeholders})
                  AND le.instrument_id = ?
                  AND le.event_type != 'REVERSAL'
                  AND NOT EXISTS (
                      SELECT 1 FROM ledger_events rev
                      WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
                  )
                ORDER BY CASE WHEN a.institution = 'Zerodha' THEN 0 WHEN a.kind = 'mf_folio' THEN 0 ELSE 1 END, a.id ASC
                """,
                (eff_pan, acc_id, *allowed_kinds, inst_id),
            ).fetchall()
            if len(primary_matches) == 1:
                snap_acc_id = int(primary_matches[0]["id"])
            elif len(primary_matches) > 1:
                preferred = [
                    r
                    for r in primary_matches
                    if r["institution"] == "Zerodha" or r["kind"] == "mf_folio"
                ]
                if len(preferred) == 1:
                    snap_acc_id = int(preferred[0]["id"])

        conn.execute(
            """
            INSERT INTO statement_snapshots (
                import_file_id, account_id, statement_account_id, instrument_id, as_of,
                reported_units, reported_value, source_kind
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                import_file_id,
                snap_acc_id,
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


def _detail_of(row: sqlite3.Row) -> dict[str, object]:
    try:
        detail = json.loads(row["detail"] or "{}")
    except json.JSONDecodeError:
        return {}
    return detail if isinstance(detail, dict) else {}


class _UndoLookups:
    """Per-undo caches, so restoring thousands of events stays linear.

    Valid for one undo transaction: import statuses do not change until the restore is
    done, and the rows read here are never modified (copies and reversals are new rows).
    """

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn
        self._commit_floors: dict[int, int | None] = {}
        self._commit_seqs: dict[int, int | None] = {}
        self._owner_pan: dict[int, str | None] = {}
        self.opening_pairs: set[tuple[int, int]] = {
            (int(r[0]), int(r[1]))
            for r in conn.execute(
                """
                SELECT DISTINCT account_id, instrument_id FROM ledger_events
                WHERE event_type = 'OPENING_LOT'
                  AND (
                      json_extract(detail, '$.demat_opening_balance') = 1
                      OR json_extract(detail, '$.opening_balance_only') = 1
                  )
                """
            )
        }

    def commit_floor(self, import_file_id: int) -> int | None:
        if import_file_id not in self._commit_floors:
            row = self.conn.execute(
                """
                SELECT json_extract(summary, '$.ledger_id_floor') FROM import_files
                WHERE id = ? AND status = 'committed'
                """,
                (import_file_id,),
            ).fetchone()
            self._commit_floors[import_file_id] = row[0] if row is not None else None
        return self._commit_floors[import_file_id]

    def committed(self, import_file_id: int) -> bool:
        return self.commit_floor(import_file_id) is not None

    def commit_seq(self, import_file_id: int) -> int | None:
        """Place of the file's current commit among all commits, if it is committed."""
        if import_file_id not in self._commit_seqs:
            row = self.conn.execute(
                """
                SELECT COALESCE(json_extract(summary, '$.commit_seq'), id) FROM import_files
                WHERE id = ? AND status = 'committed'
                """,
                (import_file_id,),
            ).fetchone()
            self._commit_seqs[import_file_id] = row[0] if row is not None else None
        return self._commit_seqs[import_file_id]

    def owner_pan(self, account_id: int) -> str | None:
        if account_id not in self._owner_pan:
            row = self.conn.execute(
                "SELECT owner_pan FROM accounts WHERE id = ?", (account_id,)
            ).fetchone()
            self._owner_pan[account_id] = row["owner_pan"] if row is not None else None
        return self._owner_pan[account_id]


def _would_conflict(lookups: _UndoLookups, incoming: sqlite3.Row, existing: sqlite3.Row) -> bool:
    """Whether preview would match `incoming` against `existing` (duplicate or conflict)."""
    if (
        incoming["source_kind"] == existing["source_kind"]
        and incoming["account_id"] == existing["account_id"]
        and incoming["dedup_key"] == existing["dedup_key"]
    ):
        return True
    if incoming["instrument_id"] != existing["instrument_id"]:
        return False
    if incoming["account_id"] == existing["account_id"]:
        if (
            incoming["trade_date"] != existing["trade_date"]
            or incoming["event_type"] != existing["event_type"]
        ):
            return False
        in_tid = str(_detail_of(incoming).get("trade_id") or "").strip()
        ex_tid = str(_detail_of(existing).get("trade_id") or "").strip()
        return not (in_tid and ex_tid and in_tid != ex_tid)
    # Cross-source match: same owner, same quantity, close amount, within two days.
    in_pan = lookups.owner_pan(int(incoming["account_id"]))
    if not in_pan or in_pan != lookups.owner_pan(int(existing["account_id"])):
        return False
    if _is_opening_only(_detail_of(incoming)):
        return False
    if _detail_of(incoming).get("cdsl_depository_txn") or _detail_of(existing).get("cdsl_depository_txn"):
        return False  # depository rows are settled against trades, not matched row by row
    for types in (ACQUISITION_TYPES, DISPOSAL_TYPES):
        if incoming["event_type"] in types:
            if existing["event_type"] not in types:
                return False
            break
    else:
        return False
    in_d = datetime.fromisoformat(incoming["trade_date"]).date()
    ex_d = datetime.fromisoformat(existing["trade_date"]).date()
    if abs((in_d - ex_d).days) > 2:
        return False
    if abs(Decimal(incoming["quantity"])) != abs(Decimal(existing["quantity"])):
        return False
    in_amt = abs(Decimal(incoming["amount"]))
    ex_amt = abs(Decimal(existing["amount"]))
    return abs(in_amt - ex_amt) <= Decimal("1.00") or in_amt == 0 or ex_amt == 0


def _find_hider(lookups: _UndoLookups, form: sqlite3.Row) -> sqlite3.Row | None:
    """The row that stands in the place of `form` among the files that are still committed.

    Replaying the surviving files in commit order, `form` is replaced by the first later file
    whose row replaced something on import and would conflict with it. A row of the same
    identity is no replacement: both files contain the same row. Rows that are themselves
    replaced still count (they replaced `form` before they were replaced), rows the user
    changed do not.
    """
    owner = form["import_file_id"]
    seq = lookups.commit_seq(int(owner)) if owner is not None else None
    if seq is None:
        return None
    day = datetime.fromisoformat(form["trade_date"]).date()
    candidates = lookups.conn.execute(
        """
        SELECT le.* FROM ledger_events le
        JOIN import_files f ON f.id = le.import_file_id
        WHERE le.instrument_id = ? AND le.trade_date BETWEEN ? AND ?
          AND le.event_type != 'REVERSAL' AND f.status = 'committed' AND f.id != ?
          AND le.id > json_extract(f.summary, '$.ledger_id_floor')
          AND COALESCE(json_extract(f.summary, '$.commit_seq'), f.id) > ?
          AND json_extract(le.detail, '$.replaces_event_id') IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events c
              WHERE c.source_kind = le.source_kind AND c.account_id = le.account_id
                AND c.dedup_key = le.dedup_key AND json_extract(c.detail, '$.restored_from') = le.id
          )
          AND (
              NOT EXISTS (
                  SELECT 1 FROM ledger_events rev
                  WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
              )
              OR EXISTS (
                  SELECT 1 FROM ledger_events rev
                  JOIN import_files rf ON rf.id = json_extract(rev.detail, '$.replaced_by_import_file_id')
                  WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
                    AND rf.status = 'committed'
                    AND rev.id > json_extract(rf.summary, '$.ledger_id_floor')
              )
          )
        ORDER BY COALESCE(json_extract(f.summary, '$.commit_seq'), f.id), le.id
        """,
        (
            form["instrument_id"],
            (day - timedelta(days=2)).isoformat(),
            (day + timedelta(days=2)).isoformat(),
            owner,
            seq,
        ),
    ).fetchall()
    for row in candidates:
        same_identity = (
            row["source_kind"] == form["source_kind"]
            and row["account_id"] == form["account_id"]
            and row["dedup_key"] == form["dedup_key"]
        )
        if same_identity or not _would_conflict(lookups, row, form):
            continue
        # A row replaces one event. While it still stands in for the event it replaced, or
        # for a copy of it, it is not free to replace another.
        taken = lookups.conn.execute(
            """
            SELECT 1 FROM ledger_events rev
            JOIN ledger_events y ON y.id = rev.related_event_id
            JOIN import_files yf ON yf.id = y.import_file_id
            WHERE rev.event_type = 'REVERSAL' AND y.id != ?
              AND json_extract(rev.detail, '$.replaced_by_import_file_id') = ?
              AND (
                  json_extract(rev.detail, '$.replacement_event_id') = ?
                  OR rev.related_event_id = ?
              )
              AND yf.status = 'committed' AND y.id > json_extract(yf.summary, '$.ledger_id_floor')
              AND NOT EXISTS (
                  SELECT 1 FROM ledger_events c
                  WHERE c.source_kind = y.source_kind AND c.account_id = y.account_id
                    AND c.dedup_key = y.dedup_key AND json_extract(c.detail, '$.restored_from') = y.id
              )
            LIMIT 1
            """,
            (
                form["id"],
                row["import_file_id"],
                row["id"],
                json.loads(row["detail"]).get("replaces_event_id"),
            ),
        ).fetchone()
        if taken is None:
            return row
    return None


def _opening_superseder(
    conn: sqlite3.Connection, account_id: int, instrument_id: int, excluded: list[int]
) -> int | None:
    """The first committed import, outside `excluded`, whose live real rows supersede an opening."""
    placeholders = ",".join("?" for _ in excluded)
    row = conn.execute(
        f"""
        SELECT MIN(le.import_file_id) FROM ledger_events le
        JOIN import_files f ON f.id = le.import_file_id
        WHERE le.account_id = ? AND le.instrument_id = ?
          AND le.event_type != 'REVERSAL'
          AND f.status = 'committed'
          AND le.import_file_id NOT IN ({placeholders})
          AND IFNULL(json_extract(le.detail, '$.opening_balance_only'), 0) = 0
          AND IFNULL(json_extract(le.detail, '$.demat_opening_balance'), 0) = 0
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        """,
        (account_id, instrument_id, *excluded),
    ).fetchone()
    return int(row[0]) if row is not None and row[0] is not None else None


def _standing_form(
    conn: sqlite3.Connection,
    source_kind: str,
    account_id: int,
    dedup_key: str,
    after_id: int,
    undone_id: int,
    origin_import_id: int | None,
    *,
    not_copies_of_undone_events: bool = False,
) -> list[sqlite3.Row]:
    """Other files' rows with this identity, written after `after_id` and still standing.

    With `not_copies_of_undone_events`, copies of the undone file's other events do not count:
    they are other occurrences of the same row, not this one.

    It is live, hidden behind a later replacement, or changed by the user (`state`). Such a row
    is the same row as the one being rebuilt: the file that contained it shares that row.
    """
    return conn.execute(
        """
        SELECT le.id, le.import_file_id,
               COALESCE(json_extract(f.summary, '$.commit_seq'), f.id, 0) AS commit_seq,
               CASE WHEN NOT EXISTS (
                        SELECT 1 FROM ledger_events rev
                        WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
                    ) THEN 'active'
                    WHEN EXISTS (
                        SELECT 1 FROM ledger_events rev
                        WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
                          AND (
                              json_extract(rev.detail, '$.user_deleted') = 1
                              OR json_extract(rev.detail, '$.user_edited') = 1
                          )
                    ) THEN 'changed'
                    ELSE 'hidden' END AS state
        FROM ledger_events le
        LEFT JOIN import_files f ON f.id = le.import_file_id
        WHERE le.source_kind = ? AND le.account_id = ? AND le.dedup_key = ?
          AND le.id > ? AND le.event_type != 'REVERSAL'
          AND IFNULL(le.import_file_id, -1) != ?
          AND IFNULL(le.import_file_id, -1) IS NOT IFNULL(?, -2)
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events c
              WHERE c.source_kind = le.source_kind AND c.account_id = le.account_id
                AND c.dedup_key = le.dedup_key
                AND json_extract(c.detail, '$.restored_from') = le.id
          )
          AND NOT EXISTS (
              SELECT 1 FROM import_duplicate_rows d
              WHERE d.matched_event_id = le.id AND d.import_file_id IS ?
          )
          AND (
              ? = 0
              OR IFNULL(json_extract(le.detail, '$.restored_from'), -1) NOT IN (
                  SELECT u.id FROM ledger_events u WHERE u.import_file_id = ? AND u.id != ?
              )
          )
          AND (
              NOT EXISTS (
                  SELECT 1 FROM ledger_events rev
                  WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
              )
              OR (
                  (f.id IS NULL OR (
                      f.status = 'committed'
                      AND le.id > json_extract(f.summary, '$.ledger_id_floor')
                  ))
                  AND EXISTS (
                      SELECT 1 FROM ledger_events rev
                      LEFT JOIN import_files rf
                        ON rf.id = json_extract(rev.detail, '$.replaced_by_import_file_id')
                      WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
                        AND (
                            json_extract(rev.detail, '$.user_deleted') = 1
                            OR json_extract(rev.detail, '$.user_edited') = 1
                            OR (
                                rf.status = 'committed'
                                AND rev.id > json_extract(rf.summary, '$.ledger_id_floor')
                            )
                        )
                  )
              )
          )
        ORDER BY commit_seq, le.id
        """,
        (
            source_kind,
            account_id,
            dedup_key,
            after_id,
            undone_id,
            origin_import_id,
            origin_import_id,
            int(not_copies_of_undone_events),
            undone_id,
            after_id,
        ),
    ).fetchall()


def _restore_one(
    conn: sqlite3.Connection,
    lookups: _UndoLookups,
    t: sqlite3.Row,
    import_file_id: int,
    now: str,
) -> int:
    """Rebuild one event that the undone import had replaced. Returns 1 if it is active again."""
    target_id = int(t["id"])
    replacing_rev_id = int(t["replacing_reversal_id"])
    if (
        conn.execute(
            """
        SELECT 1 FROM ledger_events
        WHERE source_kind = ? AND account_id = ? AND dedup_key = ?
          AND json_extract(detail, '$.restored_from') = ?
        LIMIT 1
        """,
            (t["source_kind"], t["account_id"], t["dedup_key"], target_id),
        ).fetchone()
        is not None
    ):
        return 0

    origin_import_id = t["import_file_id"]
    if origin_import_id is not None:
        origin_floor = lookups.commit_floor(origin_import_id)
        if origin_floor is None or target_id <= origin_floor:
            return 0

    # A forced re-parse of the target's own file wrote the row again after it was replaced.
    rewritten = (
        conn.execute(
            """
        SELECT id FROM ledger_events
        WHERE source_kind = ? AND account_id = ? AND dedup_key = ? AND import_file_id = ?
          AND id > ? AND event_type != 'REVERSAL'
          AND json_extract(detail, '$.restored_from') IS NULL
          AND json_extract(detail, '$.replaces_event_id') IS NOT NULL
        ORDER BY id LIMIT 1
        """,
            (t["source_kind"], t["account_id"], t["dedup_key"], origin_import_id, replacing_rev_id),
        ).fetchone()
        if origin_import_id is not None
        else None
    )
    if rewritten is not None:
        _move_duplicate_matches(conn, target_id, int(rewritten["id"]), owner=origin_import_id)
        return 0

    detail = _detail_of(t)
    opening_only = t["event_type"] == "OPENING_LOT" and _is_opening_only(detail)
    verdict, other = (
        ("show", None)
        if opening_only
        else _settle(
            conn,
            lookups,
            t,
            undone_id=import_file_id,
            after_id=_first_reversal_in_lineage(conn, target_id, replacing_rev_id),
        )
    )
    if verdict == "drop":
        return 0  # the user deleted or edited the row that stands for the target
    if verdict == "share" and other is not None:
        _share_standing_row(conn, t, int(other["id"]), other["import_file_id"])
        return 0

    new_detail = {
        **detail,
        "restored_from": target_id,
        "restored_by_undo_of_import_file_id": import_file_id,
        # Original position among same-day events, kept through copies of copies.
        "restored_root": detail.get("restored_root", target_id),
    }
    next_occ = conn.execute(
        """
        SELECT COALESCE(MAX(occurrence_index), -1) + 1 FROM ledger_events
        WHERE source_kind = ? AND account_id = ? AND dedup_key = ?
        """,
        (t["source_kind"], t["account_id"], t["dedup_key"]),
    ).fetchone()[0]
    cur = conn.execute(
        """
        INSERT INTO ledger_events (
            event_type, account_id, instrument_id, trade_date, settle_date,
            quantity, price, amount, fees, currency, related_event_id,
            source_kind, import_file_id, dedup_key, occurrence_index, detail, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            t["event_type"],
            t["account_id"],
            t["instrument_id"],
            t["trade_date"],
            t["settle_date"],
            t["quantity"],
            t["price"],
            t["amount"],
            t["fees"],
            t["currency"],
            t["related_event_id"],
            t["source_kind"],
            origin_import_id,
            t["dedup_key"],
            int(next_occ),
            json.dumps(new_detail),
            now,
        ),
    )
    new_id = int(cur.lastrowid)
    _move_duplicate_matches(conn, target_id, new_id)

    if verdict == "hide" and other is not None:
        _append_reversal_for_event(
            conn,
            new_id,
            int(other["import_file_id"]),
            now,
            {"reason": "still_replaced_after_undo", "replacement_event_id": int(other["id"])},
        )
        return 0

    pair = (int(t["account_id"]), int(t["instrument_id"]))
    if opening_only:
        lookups.opening_pairs.add(pair)
        excluded = [import_file_id] + (
            [int(origin_import_id)] if origin_import_id is not None else []
        )
        still_superseded_by = _opening_superseder(
            conn, int(t["account_id"]), int(t["instrument_id"]), excluded
        )
        if still_superseded_by is not None:
            _append_reversal_for_event(
                conn,
                new_id,
                still_superseded_by,
                now,
                {"reason": "still_superseded_after_undo"},
            )
            return 0
    elif origin_import_id is not None and pair in lookups.opening_pairs:
        # A real trade supersedes opening balances on its account and instrument, as on commit.
        superseded = conn.execute(
            """
            SELECT le.id FROM ledger_events le
            WHERE le.account_id = ? AND le.instrument_id = ?
              AND le.event_type = 'OPENING_LOT'
              AND (
                  json_extract(le.detail, '$.demat_opening_balance') = 1
                  OR json_extract(le.detail, '$.opening_balance_only') = 1
              )
              AND NOT EXISTS (
                  SELECT 1 FROM ledger_events rev
                  WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
              )
            """,
            (t["account_id"], t["instrument_id"]),
        ).fetchall()
        for lot in superseded:
            _append_reversal_for_event(
                conn,
                int(lot["id"]),
                int(origin_import_id),
                now,
                {"reason": "superseded_by_restored_event", "replacement_event_id": new_id},
            )

    return 1


def _first_reversal_in_lineage(conn: sqlite3.Connection, event_id: int, default: int) -> int:
    """The id of the first reversal of the event or of any earlier row it is a copy of."""
    ids: list[int] = []
    current: int | None = event_id
    while current is not None and current not in ids:
        ids.append(current)
        row = conn.execute("SELECT detail FROM ledger_events WHERE id = ?", (current,)).fetchone()
        origin = _detail_of(row).get("restored_from") if row is not None else None
        current = int(origin) if origin is not None else None  # type: ignore[arg-type]
    placeholders = ",".join("?" for _ in ids)
    first = conn.execute(
        f"""
        SELECT MIN(id) FROM ledger_events
        WHERE event_type = 'REVERSAL' AND related_event_id IN ({placeholders})
        """,
        ids,
    ).fetchone()[0]
    return int(first) if first is not None else default


def _settle(
    conn: sqlite3.Connection,
    lookups: _UndoLookups,
    form: Mapping[str, Any],
    *,
    after_id: int,
    undone_id: int,
    not_copies_of_undone_events: bool = False,
) -> tuple[str, sqlite3.Row | None]:
    """Decide what happens to a row of a surviving file that has to be written again.

    - ("share", row): the same row already stands for another file. Both files share it.
    - ("drop", None): the user changed the row that stands for it; nothing comes back.
    - ("hide", row): a later surviving file replaced it; write it reversed on that file's behalf.
    - ("show", None): write it as a live row.

    As on a fresh import of the surviving files, the row belongs to the version of the trade
    that lasts until the first later file whose row replaced it. A row of the same identity
    written before that point is the same row; one written after it is a later version.
    """
    hider = _find_hider(lookups, form)
    limit = lookups.commit_seq(int(hider["import_file_id"])) if hider is not None else None
    for standing in _standing_form(
        conn,
        form["source_kind"],
        form["account_id"],
        form["dedup_key"],
        after_id,
        undone_id,
        form["import_file_id"],
        not_copies_of_undone_events=not_copies_of_undone_events,
    ):
        if limit is not None and standing["commit_seq"] >= limit:
            continue
        return ("drop" if standing["state"] == "changed" else "share"), standing
    return ("hide", hider) if hider is not None else ("show", None)


def _restore_replaced_events(
    conn: sqlite3.Connection, import_file_id: int, now: str
) -> list[_UndoJob]:
    """Re-append the events that `import_file_id` reversed when it was last committed.

    `commit_import` reverses older events in two cases: a conflict resolved with
    `replace_existing`, and demat opening balances superseded by real transactions. Those
    REVERSAL rows carry this import's id and `replaced_by_import_file_id` in `detail`.
    The ledger is append-only, so a replaced event cannot be "un-reversed"; instead a copy
    is appended with the original `import_file_id`, `source_kind` and `dedup_key`, the next
    free `occurrence_index`, and `restored_from` in `detail`. Must run inside a write
    transaction, after this import's own events have been reversed.

    The copy carries its prior sort position so the engine and conflict detection
    keep its place among same-day events.

    Only reversals made by the import's latest commit count: their ids are above the
    `ledger_id_floor` stored in `import_files.summary` when the file was (re)committed
    after being undone (a forced re-parse of a still-committed file keeps the floor).
    An event is not restored when:
    - it was already restored once (so undoing twice is a no-op, and a restored copy the
      user later deleted stays deleted);
    - its own import has since been undone (undo A, then undo B, must not bring A back);
    - an event with the same dedup identity, other than a restored copy or a row of this
      import, was added after the replacement and is still active, was deleted/edited by
      the user during a live import (e.g. its file was imported again meanwhile).

    The result must equal never having imported this batch. Each restored row is settled
    by `_settle` against the files that survive, in commit order, not by following the old
    chain of replacements:
    - if a row of the same identity from an earlier-committed surviving file already stands
      for it, both files share that row (link rows) and nothing is appended;
    - if a later-committed surviving file holds a row that replaced it (it would conflict
      with it and has a different identity), the copy is appended and immediately reversed
      on that file's behalf, so undoing that file later brings it back. A later row is
      spent once it has replaced a row, so two identical rows are hidden by two replacers,
      not by one;
    - an opening balance whose account and instrument still have real transactions from
      another committed import is hidden the same way;
    - otherwise it is appended as a live row. A restored real trade supersedes opening
      balances active on its account and instrument, as `commit_import` does.

    Returns the jobs that do this. `reverse_import` runs them together with the shared-row
    jobs, latest-committed file first, so each job sees what the later files already wrote.
    """
    replaced = conn.execute(
        """
        SELECT rev.id AS replacing_reversal_id, le.*
        FROM ledger_events rev
        JOIN ledger_events le ON le.id = rev.related_event_id
        JOIN import_files f ON f.id = rev.import_file_id
        WHERE rev.event_type = 'REVERSAL' AND rev.import_file_id = ?
          AND json_extract(rev.detail, '$.replaced_by_import_file_id') = ?
          AND rev.id > json_extract(f.summary, '$.ledger_id_floor')
          AND le.event_type != 'REVERSAL'
        ORDER BY rev.id ASC
        """,
        (import_file_id, import_file_id),
    ).fetchall()

    lookups = _UndoLookups(conn)
    return [
        (
            _owner_order(lookups, t["import_file_id"]),
            1,
            int(t["id"]),
            lambda t=t: _restore_one(conn, lookups, t, import_file_id, now),
        )
        for t in replaced
    ]


def _move_duplicate_matches(
    conn: sqlite3.Connection, old_id: int, new_id: int, *, owner: int | None = None
) -> None:
    """Point the files that share `old_id` at `new_id`. `owner` is the file new_id belongs to."""
    conn.execute(
        """
        UPDATE OR IGNORE import_duplicate_rows SET matched_event_id = ?
        WHERE matched_event_id = ? AND import_file_id IS NOT ?
        """,
        (new_id, old_id, owner),
    )
    # A file does not share a row with itself, and one file has one link per event.
    conn.execute("DELETE FROM import_duplicate_rows WHERE matched_event_id = ?", (old_id,))


def _share_standing_row(
    conn: sqlite3.Connection, target: sqlite3.Row, standing_id: int, owner: int | None
) -> None:
    """An active row of file `owner` stands in for `target`, whose file also contains it."""
    _move_duplicate_matches(conn, int(target["id"]), standing_id, owner=owner)
    origin = target["import_file_id"]
    if origin is None or origin == owner:
        return
    detail = _detail_of(target)
    position = int(detail.get("restored_root") or target["id"])
    row_index = int(detail.get("restored_row_index") or 0) - 1
    for key in ("replaces_event_id", "restored_from", "restored_by_undo_of_import_file_id"):
        detail.pop(key, None)
    values = _import_event_values_of_row(target, detail)
    conn.execute(
        """
        INSERT OR IGNORE INTO import_duplicate_rows (
            import_file_id, account_id, instrument_id, dedup_key, occurrence_index,
            matched_event_id, after_event_id, row_index, event_data
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            origin, target["account_id"], target["instrument_id"], target["dedup_key"],
            target["occurrence_index"], standing_id, position, row_index, json.dumps(values),
        ),
    )


def _import_event_values_of_row(row: sqlite3.Row, detail: Mapping[str, object]) -> dict[str, object]:
    return {
        **{
            key: row[key]
            for key in (
                "event_type", "trade_date", "settle_date", "quantity", "price", "amount", "fees",
                "currency",
            )
        },
        "detail": dict(detail),
    }


def _append_duplicate_row(
    conn: sqlite3.Connection, row: sqlite3.Row, values: dict[str, Any], now: str
) -> int:
    values["detail"].update(
        restored_root=row["after_event_id"],
        restored_commit=row["commit_seq"],
        restored_row_index=row["row_index"] + 1,
    )
    conn.execute(
        """
        DELETE FROM import_duplicate_rows
        WHERE import_file_id = ? AND account_id = ? AND dedup_key = ? AND occurrence_index = ?
        """,
        (row["import_file_id"], row["account_id"], row["dedup_key"], row["occurrence_index"]),
    )
    return _append_import_event(
        conn, row["import_file_id"], row["source_kind"], row["account_id"], row["instrument_id"],
        row["dedup_key"], row["occurrence_index"], values, now,
    )


_UndoJob = tuple[int, int, int, Callable[[], int]]


def _owner_order(lookups: _UndoLookups, import_file_id: object) -> int:
    """Sort key that puts the latest-committed file first (rows without a file last)."""
    seq = lookups.commit_seq(int(import_file_id)) if import_file_id is not None else None  # type: ignore[call-overload]
    return -(seq or 0)


def _keep_shared_rows(conn: sqlite3.Connection, undone_id: int, now: str) -> list[_UndoJob]:
    """Give each shared occurrence to the surviving import that committed first."""
    candidates = conn.execute(
        """
        SELECT d.*, f.source_kind, json_extract(f.summary, '$.commit_seq') AS commit_seq,
               le.detail AS matched_detail
        FROM ledger_events le
        JOIN import_duplicate_rows d ON d.matched_event_id = le.id
        JOIN import_files f ON f.id = d.import_file_id
        WHERE le.import_file_id = ? AND f.status = 'committed'
        ORDER BY le.id, commit_seq, d.rowid
        """,
        (undone_id,),
    ).fetchall()
    lookups = _UndoLookups(conn)
    transferred: set[int] = set()
    jobs: list[_UndoJob] = []
    for row in candidates:
        if row["matched_event_id"] in transferred:
            continue
        transferred.add(row["matched_event_id"])
        jobs.append(
            (
                _owner_order(lookups, row["import_file_id"]),
                0,
                int(row["matched_event_id"]),
                lambda row=row: _share_one(conn, lookups, row, undone_id, now),
            )
        )
    return jobs


def _share_one(
    conn: sqlite3.Connection, lookups: _UndoLookups, row: sqlite3.Row, undone_id: int, now: str
) -> int:
    """Append the surviving file's own copy of a row the undone file held. 1 if it is active."""
    old_id = row["matched_event_id"]
    old_detail = json.loads(row["matched_detail"])
    values = json.loads(row["event_data"])
    detail = values["detail"]
    opening_only = values["event_type"] == "OPENING_LOT" and _is_opening_only(detail)
    verdict, other = ("show", None)
    if not opening_only:
        form = {
            "id": -1,
            "import_file_id": row["import_file_id"],
            "source_kind": row["source_kind"],
            "account_id": row["account_id"],
            "instrument_id": row["instrument_id"],
            "dedup_key": row["dedup_key"],
            "trade_date": values["trade_date"],
            "event_type": values["event_type"],
            "quantity": values["quantity"],
            "amount": values["amount"],
            "detail": json.dumps(
                {**detail, "replaces_event_id": old_detail.get("replaces_event_id")}
            ),
        }
        verdict, other = _settle(
            conn,
            lookups,
            form,
            undone_id=undone_id,
            not_copies_of_undone_events=True,
            after_id=_first_reversal_in_lineage(conn, old_id, old_id),
        )
    if verdict in ("share", "drop") and other is not None:
        # The same row already stands for another file: every file that had it shares that one.
        _move_duplicate_matches(conn, old_id, int(other["id"]), owner=other["import_file_id"])
        return 0
    detail["restored_from"] = old_id
    if "replaces_event_id" in old_detail:
        detail["replaces_event_id"] = old_detail["replaces_event_id"]
    new_id = _append_duplicate_row(conn, row, values, now)
    _move_duplicate_matches(conn, old_id, new_id)

    # The row stays replaced if a surviving file replaced it, as on a fresh import.
    if opening_only:
        superseder = _opening_superseder(
            conn,
            int(row["account_id"]),
            int(row["instrument_id"]),
            [undone_id, int(row["import_file_id"])],
        )
        hider_import, hider_event = superseder, None
    elif verdict == "hide" and other is not None:
        hider_import, hider_event = int(other["import_file_id"]), int(other["id"])
    else:
        hider_import, hider_event = None, None
    if hider_import is None:
        return 1
    extra: dict[str, object] = {"reason": "shared_row_still_replaced"}
    if hider_event is not None:
        extra["replacement_event_id"] = hider_event
    _append_reversal_for_event(conn, new_id, hider_import, now, extra)
    return 0


def _restore_skipped_openings(conn: sqlite3.Connection, undone_id: int, now: str) -> int:
    """Give snapshot-only imports an opening balance once their prior history is gone."""
    pending = conn.execute(
        """
        SELECT d.*, f.source_kind, json_extract(f.summary, '$.commit_seq') AS commit_seq,
               a.owner_pan, i.kind
        FROM import_duplicate_rows d
        JOIN import_files f ON f.id = d.import_file_id
        JOIN accounts a ON a.id = d.account_id
        JOIN instruments i ON i.id = d.instrument_id
        WHERE d.matched_event_id IS NULL AND f.status = 'committed' AND a.status = 'active'
          AND d.instrument_id IN (
              SELECT le.instrument_id FROM ledger_events le WHERE le.import_file_id = ?
          )
        ORDER BY json_extract(f.summary, '$.commit_seq'), f.id,
                 d.account_id, d.instrument_id, d.occurrence_index
        """,
        (undone_id,),
    ).fetchall()
    restored = 0
    # Check a file's rows together, as preview does before inserting any of them.
    # An exact match already promoted from the same file belongs to this group.
    for _, rows in itertools.groupby(pending, key=lambda row: row["import_file_id"]):
        due = [
            row for row in rows
            if not _has_active_history(
                conn, row["account_id"], row["instrument_id"], exclude_openings_of=row["import_file_id"],
            )
            and (
                row["owner_pan"] is None or _find_other_pan_history_account(
                    conn, row["owner_pan"], row["instrument_id"], row["account_id"], row["kind"],
                ) is None
            )
        ]
        for row in due:
            values = json.loads(row["event_data"])
            _append_duplicate_row(conn, row, values, now)
            conn.execute(
                """
                UPDATE statement_snapshots SET account_id = statement_account_id
                WHERE import_file_id = ? AND statement_account_id = ? AND instrument_id = ?
                """,
                (row["import_file_id"], row["account_id"], row["instrument_id"]),
            )
            restored += 1
    return restored


def reverse_import(conn: sqlite3.Connection, import_file_id: int) -> ReverseImportResult:
    """Undo an import batch in one transaction (append-only; never deletes ledger rows).

    Reverses the batch's active events and removes its snapshots. Shared rows are
    appended under a surviving file's id, and older events the batch replaced or
    superseded are restored. Undoing a reversed batch writes nothing.
    """
    now = datetime.now(UTC).isoformat()
    reversed_count = 0
    with write_tx(conn):
        status = conn.execute(
            "SELECT status FROM import_files WHERE id = ?", (import_file_id,)
        ).fetchone()
        if status is not None and status["status"] == "reversed":
            return ReverseImportResult(
                import_file_id=import_file_id, reversed_events=0, restored_events=0
            )
        rows = conn.execute(
            """
            SELECT le.* FROM ledger_events le
            WHERE le.import_file_id = ? AND le.event_type != 'REVERSAL'
              AND NOT EXISTS (
                  SELECT 1 FROM ledger_events r
                  WHERE r.event_type = 'REVERSAL' AND r.related_event_id = le.id
              )
            """,
            (import_file_id,),
        ).fetchall()

        for r in rows:
            dkey = hashlib.sha256(f"REVERSAL|{r['id']}".encode()).hexdigest()[:32]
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
                    json.dumps({"reversed_event_id": r["id"]}),
                    now,
                ),
            )
            reversed_count += 1

        conn.execute(
            "DELETE FROM statement_snapshots WHERE import_file_id = ?",
            (import_file_id,),
        )
        conn.execute(
            "UPDATE import_files SET status = 'reversed' WHERE id = ?",
            (import_file_id,),
        )
        conn.execute(
            "DELETE FROM import_duplicate_rows WHERE import_file_id = ?", (import_file_id,)
        )
        # Rebuild what the surviving files still contain. A later file's row decides whether an
        # earlier file's row stays replaced, so the latest-committed file goes first.
        jobs = [
            *_keep_shared_rows(conn, import_file_id, now),
            *_restore_replaced_events(conn, import_file_id, now),
        ]
        restored_count = sum(job() for _, _, _, job in sorted(jobs, key=lambda j: j[:3]))
        restored_count += _restore_skipped_openings(conn, import_file_id, now)
    return ReverseImportResult(
        import_file_id=import_file_id,
        reversed_events=reversed_count,
        restored_events=restored_count,
    )
