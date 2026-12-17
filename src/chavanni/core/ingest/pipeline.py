"""Two-step preview/commit ingestion pipeline and import reversal."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import re
import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from chavanni.core.config import Config
from chavanni.core.db.connect import write_tx
from chavanni.core.ingest.depository import (
    IncomingRow,
    SettlementPlan,
    append_settlement_reversal,
    plan_settlements,
    plan_stored_debit_rehomes,
    remainder_detail,
    scale_amount,
    settled_detail,
)
from chavanni.core.ingest.models import (
    DiffEvent,
    ImportPreview,
    ImportResult,
    IngestionError,
    ParsedAccount,
    ParsedEvent,
    ParsedInstrument,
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
from chavanni.core.ledger.mutations import list_ignored_instruments, match_ignored_instrument
from chavanni.core.secrets import get_secret, list_secret_names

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


def _has_active_history(conn: sqlite3.Connection, account_id: int, instrument_id: int) -> bool:
    row = conn.execute(
        """
        SELECT 1 FROM ledger_events le
        WHERE le.account_id = ? AND le.instrument_id = ?
          AND le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        LIMIT 1
        """,
        (account_id, instrument_id),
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


def _logical_source_occurrence(row: sqlite3.Row) -> int:
    """The source row's occurrence for dedup, collapsing settlement-split halves."""
    detail = _detail_of(row)
    src_occ = detail.get("source_occurrence_index")
    if isinstance(src_occ, int):
        return src_occ
    return int(row["occurrence_index"])


def _active_events_for_dedup(
    conn: sqlite3.Connection,
    source_kind: str,
    account_id: int,
    dedup_key: str,
) -> list[sqlite3.Row]:
    rows = conn.execute(
        """
        SELECT le.id, le.trade_date, le.quantity, le.amount, le.price, le.occurrence_index, le.detail
        FROM ledger_events le
        WHERE le.source_kind = ?
          AND (le.account_id = ? OR json_extract(le.detail, '$.depository_account_id') = ?)
          AND le.dedup_key = ?
          AND le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        ORDER BY le.occurrence_index ASC, le.id ASC
        """,
        (source_kind, account_id, account_id, dedup_key),
    ).fetchall()
    # A settlement split creates two active rows (settled part + remainder) for ONE source row.
    # Group them by the source occurrence so a later overlapping file still sees one imported row,
    # not two.
    logical: dict[int, sqlite3.Row] = {}
    for row in rows:
        logical.setdefault(_logical_source_occurrence(row), row)
    return list(logical.values())


def _user_suppressed_count_for_dedup(
    conn: sqlite3.Connection,
    source_kind: str,
    account_id: int,
    dedup_key: str,
) -> int:
    """Count imported source rows reversed explicitly by user edit/deletion (not batch reversal).

    Collapses split halves by `source_occurrence_index` and does not count a source occurrence that
    still has an active row, so editing or deleting one half of a split never invents a second
    imported row for an overlapping file.
    """
    active_keys = {
        _logical_source_occurrence(row)
        for row in _active_events_for_dedup(conn, source_kind, account_id, dedup_key)
    }
    rows = conn.execute(
        """
        SELECT le.id, le.occurrence_index, le.detail FROM ledger_events le
        WHERE le.source_kind = ?
          AND (le.account_id = ? OR json_extract(le.detail, '$.depository_account_id') = ?)
          AND le.dedup_key = ?
          AND le.event_type != 'REVERSAL'
          AND EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL'
                AND rev.related_event_id = le.id
                AND (
                    json_extract(rev.detail, '$.user_deleted') = 1
                    OR json_extract(rev.detail, '$.user_edited') = 1
                )
          )
        """,
        (source_kind, account_id, account_id, dedup_key),
    ).fetchall()
    suppressed_keys = {_logical_source_occurrence(row) for row in rows} - active_keys
    return len(suppressed_keys)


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
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        ORDER BY COALESCE(json_extract(le.detail, '$.restored_root'), le.id) ASC, le.id ASC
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
) -> ImportPreview:
    """Pure read-only preview: classifies +New, =Duplicate, !Conflict and PAN confirmations."""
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
    effective_pan_by_key: dict[str, str | None] = {}
    secondary_joint_keys: set[str] = set()

    for acc in parsed.accounts:
        row = _find_existing_account(conn, acc)
        existing_pan = row["owner_pan"] if row else None
        if row:
            existing_acc_ids[acc.account_key] = int(row["id"])

        is_secondary = False
        if acc.holding_pattern == "joint" and existing_pan and acc.detected_pan and existing_pan != acc.detected_pan:
            is_secondary = True
            secondary_joint_keys.add(acc.account_key)

        needs_conf = existing_pan is None or (
            acc.detected_pan is not None and existing_pan != acc.detected_pan and not is_secondary
        )
        if acc.external_id == "ZERODHA-PRIMARY" and row is not None and acc.detected_pan is None:
            needs_conf = True

        effective_pan_by_key[acc.account_key] = acc.detected_pan or existing_pan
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

        if status == "new" and acc_id is not None and inst_row is not None:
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
                    ORDER BY COALESCE(json_extract(le.detail, '$.restored_root'), le.id) ASC, le.id ASC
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
            )
        )
        if status == "new":
            incoming_rows.append(
                IncomingRow(
                    row_index=row_idx,
                    event=ev,
                    pan=eff_pan or assumed_pan,
                    instrument_id=int(inst_row["id"]) if inst_row is not None else None,
                    account_label=acc_label,
                )
            )

    settled_depository = _apply_settlement_preview(conn, diff_events, incoming_rows)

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
        diff_events=diff_events,
        snapshots=filtered_snapshots,
        warnings=warnings,
        settled_depository=settled_depository,
    )


def _apply_settlement_preview(
    conn: sqlite3.Connection,
    diff_events: list[DiffEvent],
    incoming_rows: list[IncomingRow],
) -> list[SettledDepositoryRow]:
    """Mark depository rows that broker trades settle (or that need a decision), in place.

    Also lists the stored depository rows that this file's broker trades will settle. Read only.
    """
    settled_stored: list[SettledDepositoryRow] = []
    if not incoming_rows:
        return settled_stored
    dep_plan = plan_settlements(conn, incoming_rows, depository_file=True)
    for idx, d in enumerate(diff_events):
        decision = dep_plan.incoming.get(d.row_index)
        if decision is None or d.status != "new":
            continue
        diff_events[idx] = dataclasses.replace(
            d,
            status="settles" if decision.question is None else "question",
            reason=decision.reason,
            settled_quantity=decision.settled,
            question_kind=decision.question,
        )
    brk_plan = plan_settlements(conn, incoming_rows, depository_file=False)
    for st in brk_plan.stored:
        settled_stored.append(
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
        )
    return settled_stored


def preview_import_with_auto_unlock(
    conn: sqlite3.Connection,
    config: Config,
    raw_bytes: bytes,
    filename: str,
    *,
    password: str | None = None,
    source_kind: str | None = None,
    force_reparse: bool = False,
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


def _ledger_id_floor(conn: sqlite3.Connection, existing_imp: sqlite3.Row | None) -> int | None:
    """Floor for a commit's ledger ids; None for a file committed before floors existed."""
    if existing_imp is not None and existing_imp["status"] == "committed":
        try:
            prior_summary = json.loads(existing_imp["summary"] or "{}")
        except json.JSONDecodeError:
            prior_summary = {}
        if isinstance(prior_summary, dict) and "ledger_id_floor" in prior_summary:
            return int(prior_summary["ledger_id_floor"])
        return None
    return int(conn.execute("SELECT COALESCE(MAX(id), 0) FROM ledger_events").fetchone()[0])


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
                f"Invalid PAN format '{pan_val}' for {acc_k}. Expected e.g. ABCDE1234F."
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
    inserted_events = 0
    skipped_dups = preview.duplicate_count
    inserted_snaps = 0
    secondary_joint_keys = {
        u.account_key for u in preview.unconfirmed_accounts if u.is_secondary_joint_copy
    }

    with write_tx(conn):
        existing_imp = conn.execute(
            "SELECT id, status, summary FROM import_files WHERE sha256 = ? AND parser_version = ?",
            (preview.file_sha256, preview.parser_version),
        ).fetchone()
        if existing_imp is not None and existing_imp["status"] == "committed" and not force_reparse:
            return ImportResult(
                import_file_id=int(existing_imp["id"]),
                file_sha256=preview.file_sha256,
                already_imported=True,
                inserted_events=0,
                skipped_duplicates=preview.duplicate_count,
                inserted_snapshots=0,
                warnings=preview.warnings,
            )

        # Ledger rows of this file's current commit all have ids above `ledger_id_floor`, so
        # undo can tell them from rows of an earlier, already undone commit of the same file.
        # A forced re-parse of a still-committed file continues that commit and keeps it.
        summary: dict[str, object] = {"warnings": preview.warnings}
        floor = _ledger_id_floor(conn, existing_imp)
        if floor is not None:
            summary["ledger_id_floor"] = floor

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
        for acc in preview.accounts:
            pan = confirmations.get(acc.account_key) or acc.detected_pan
            if pan and not PAN_FORMAT_RE.match(pan):
                raise IngestionError(f"Invalid detected PAN '{pan}' for {acc.external_id}.")
            if pan:
                _upsert_pan(conn, pan, now)
            if acc.account_key in overrides:
                acc_id = overrides[acc.account_key]
                acc_row = conn.execute("SELECT owner_pan FROM accounts WHERE id = ?", (acc_id,)).fetchone()
                existing_acc_pan = acc_row["owner_pan"] if acc_row else None
                eff_pan = existing_acc_pan or pan
                if pan and acc_row and existing_acc_pan is None:
                    conn.execute(
                        "UPDATE accounts SET owner_pan = ?, owner_confirmed_at = ? WHERE id = ?",
                        (pan, now, acc_id),
                    )
            else:
                acc_id = _upsert_account(conn, acc, pan, now)
                acc_row = conn.execute("SELECT owner_pan FROM accounts WHERE id = ?", (acc_id,)).fetchone()
                eff_pan = pan or (acc_row["owner_pan"] if acc_row else None)
            account_ids[acc.account_key] = acc_id
            account_pans[acc.account_key] = eff_pan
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
                ) + _user_suppressed_count_for_dedup(conn, preview.source_kind, acc_id, ev.dedup_key)
            return active_count_cache[ckey]

        def _append_event(
            ev: ParsedEvent,
            acc_id: int,
            inst_id: int,
            *,
            quantity: Decimal,
            amount: Decimal,
            detail: Mapping[str, object],
            source_kind: str | None = None,
            event_import_id: int | None = None,
        ) -> int:
            src = source_kind or preview.source_kind
            occ = ev.occurrence_index
            while (
                conn.execute(
                    """
                    SELECT 1 FROM ledger_events
                    WHERE source_kind = ? AND account_id = ? AND dedup_key = ? AND occurrence_index = ?
                    """,
                    (src, acc_id, ev.dedup_key, occ),
                ).fetchone()
                is not None
            ):
                occ += 1
            cur_ins = conn.execute(
                """
                INSERT INTO ledger_events (
                    event_type, account_id, instrument_id, trade_date, settle_date,
                    quantity, price, amount, fees, currency, source_kind,
                    import_file_id, dedup_key, occurrence_index, detail, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ev.event_type,
                    acc_id,
                    inst_id,
                    ev.trade_date.isoformat(),
                    ev.settle_date.isoformat() if ev.settle_date else None,
                    str(quantity),
                    str(ev.price),
                    str(amount),
                    str(ev.fees),
                    ev.currency,
                    src,
                    event_import_id if event_import_id is not None else import_file_id,
                    ev.dedup_key,
                    occ,
                    json.dumps(detail),
                    now,
                ),
            )
            return int(cur_ins.lastrowid)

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

        # Depository rows (CDSL) that broker trades already settle are not more units, and rows
        # nothing settles are asked about (issue #14). Planned now, against the ledger as it is at
        # commit, because the preview may be older (several files are previewed before the first is
        # committed) and the PAN may only have been confirmed since.
        dep_plan = SettlementPlan()
        dep_candidates: list[IncomingRow] = []
        for diff in preview.diff_events:
            ev = diff.event
            if diff.status not in ("new", "settles", "question"):
                continue
            if ev.event_type not in ("TRANSFER_IN", "TRANSFER_OUT") or not ev.detail.get("cdsl_depository_txn"):
                continue
            c_acc = account_ids[ev.account_key]
            if ev.occurrence_index < _occurrences_held(c_acc, ev):
                continue  # already in the ledger: the loop below skips it as a duplicate
            dep_candidates.append(
                IncomingRow(
                    row_index=diff.row_index,
                    event=ev,
                    pan=account_pans.get(ev.account_key),
                    instrument_id=instrument_ids[ev.instrument_key],
                    account_label=diff.account_label,
                )
            )
        if dep_candidates:
            dep_plan = plan_settlements(conn, dep_candidates, depository_file=True)
            unanswered = [
                d
                for d in dep_plan.incoming.values()
                if d.question is not None and resolutions.get(d.row_index) not in VALID_QUESTION_ANSWERS
            ]
            if unanswered:
                raise IngestionError(
                    f"{len(unanswered)} unmatched depository row(s) need an answer: broker trades do not "
                    "settle them, so choose to add or skip each one. Preview the file again to see them."
                )

        broker_inserted: list[IncomingRow] = []
        inserted_ids: dict[int, int] = {}
        settled_events = 0

        for diff in preview.diff_events:
            if diff.status == "duplicate":
                continue
            action = "insert"
            replaced_event_id: int | None = None
            if diff.status == "conflict":
                action = resolutions.get(
                    diff.row_index,
                    "keep_both" if include_conflicts else "skip",
                )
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
                    _append_reversal_for_event(
                        conn,
                        diff.conflicting_event_id,
                        import_file_id,
                        now,
                        {"reason": "replace_existing"},
                    )
                    # Link every replacing row to what it replaced (also when an earlier row of
                    # this file already reversed it), so undo can follow replacement chains.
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
                continue

            decision = dep_plan.incoming.get(diff.row_index) if diff.status != "conflict" else None
            if decision is not None:
                qty = abs(ev.quantity)
                answer = resolutions.get(diff.row_index)
                source_occ = int(ev.detail.get("source_occurrence_index", ev.occurrence_index))
                if decision.allocations:
                    # The settled part is kept as a row that counts for no units while the broker
                    # trades that settle it are live.
                    _append_event(
                        ev,
                        acc_id,
                        inst_id,
                        quantity=decision.settled,
                        amount=scale_amount(ev.amount, decision.settled, qty),
                        detail=settled_detail(
                            ev.detail,
                            decision.allocations,
                            decision.settled,
                            source_occurrence=source_occ,
                        ),
                    )
                    settled_events += 1
                if decision.remainder > 0:
                    if decision.question is not None and answer != "add":
                        skipped_dups += 1
                    else:
                        home = decision.home_account_id
                        rem_detail = remainder_detail(
                            ev.detail,
                            decision.settled,
                            confirmed=decision.question is not None,
                            source_occurrence=source_occ,
                        )
                        if home is not None and home != acc_id:
                            rem_detail["depository_account_id"] = acc_id
                        else:
                            home = acc_id
                            _supersede_opening_balances(acc_id, inst_id)
                        _append_event(
                            ev,
                            home,
                            inst_id,
                            quantity=decision.remainder,
                            amount=scale_amount(ev.amount, decision.remainder, qty),
                            detail=rem_detail,
                        )
                        inserted_events += 1
                active_count_cache[ckey] += 1
                continue

            if not is_opening_only:
                _supersede_opening_balances(acc_id, inst_id)

            new_id = _append_event(
                ev,
                acc_id,
                inst_id,
                quantity=ev.quantity,
                amount=ev.amount,
                detail=_link_replacement(ev.detail, replaced_event_id),
            )
            active_count_cache[ckey] += 1
            inserted_events += 1
            if ev.event_type in ("BUY", "SELL"):
                inserted_ids[diff.row_index] = new_id
                broker_inserted.append(
                    IncomingRow(
                        row_index=diff.row_index,
                        event=ev,
                        pan=account_pans.get(ev.account_key),
                        instrument_id=inst_id,
                        account_label=diff.account_label,
                        ledger_event_id=new_id,
                    )
                )

        # Depository credits stored by an earlier file that this file's trades now settle: reverse
        # each one and keep a settled copy (and a remainder row for what nothing settles).
        settled_stored_rows = 0
        settled_stored_accounts: set[int] = set()
        if broker_inserted:
            for st in plan_settlements(conn, broker_inserted, depository_file=False).stored:
                target = conn.execute("SELECT * FROM ledger_events WHERE id = ?", (st.event.id,)).fetchone()
                if target is None:
                    continue
                append_settlement_reversal(conn, target, import_file_id, now)
                base = st.event
                settled_stored_accounts.add(base.account_id)
                parsed_like = ParsedEvent(
                    account_key="",
                    instrument_key="",
                    event_type=base.event_type,
                    trade_date=base.trade_date,
                    settle_date=base.settle_date,
                    quantity=base.quantity,
                    price=base.price,
                    amount=base.amount,
                    fees=base.fees,
                    currency=base.currency,
                    dedup_key=base.dedup_key,
                    occurrence_index=base.occurrence_index,
                )
                def _settled_ref(ref: object) -> int | None:
                    value = int(ref)  # type: ignore[call-overload]
                    if value < 0:
                        return inserted_ids.get(-value - 1)
                    return value

                allocs = tuple(
                    dataclasses.replace(
                        a,
                        refs=tuple(
                            mapped
                            for r in a.refs
                            if (mapped := _settled_ref(r)) is not None
                        ),
                    )
                    for a in st.allocations
                )
                qty = abs(base.quantity)
                source_occ = int(base.detail.get("source_occurrence_index", base.occurrence_index))
                if st.existing_dormant is not None:
                    existing = st.existing_dormant
                    existing_qty = abs(existing.quantity)
                    if existing_qty > 0:
                        # Keep the already-settled part of a split stored row as its own settled
                        # copy; reversing the whole DB row must not lose that quantity.
                        existing_detail = dict(existing.detail)
                        existing_detail.pop("confirmed_transfer", None)
                        existing_detail["settled_quantity"] = str(existing_qty)
                        existing_occ = int(
                            existing_detail.get("source_occurrence_index", source_occ)
                        )
                        existing_detail["source_occurrence_index"] = existing_occ
                        _append_event(
                            parsed_like,
                            existing.account_id,
                            existing.instrument_id,
                            quantity=existing_qty,
                            amount=existing.amount,
                            detail=existing_detail,
                            source_kind=base.source_kind,
                            event_import_id=base.import_file_id,
                        )
                _append_event(
                    parsed_like,
                    base.account_id,
                    base.instrument_id,
                    quantity=st.settled,
                    amount=scale_amount(base.amount, st.settled, qty),
                    detail=settled_detail(
                        base.detail, allocs, st.settled, source_occurrence=source_occ
                    ),
                    source_kind=base.source_kind,
                    event_import_id=base.import_file_id,
                )
                if st.remainder > 0:
                    _append_event(
                        parsed_like,
                        base.account_id,
                        base.instrument_id,
                        quantity=st.remainder,
                        amount=scale_amount(base.amount, st.remainder, qty),
                        detail=remainder_detail(
                            base.detail,
                            st.settled,
                            confirmed=False,
                            remainder_of=base.id,
                            source_occurrence=source_occ,
                        ),
                        source_kind=base.source_kind,
                        event_import_id=base.import_file_id,
                    )
                settled_stored_rows += 1

            # A debit on the same demat account can be left with no lots once its credits became
            # dormant. Re-home it to the account that holds enough units at that date (usually the
            # broker account) so the sale is not silently dropped.
            rehome_instruments = sorted(
                {instrument_ids[ir.event.instrument_key] for ir in broker_inserted}
            )
            for base, target_acc_id in plan_stored_debit_rehomes(
                conn, rehome_instruments, settled_stored_accounts
            ):
                if not _append_reversal_for_event(
                    conn,
                    base.id,
                    import_file_id,
                    now,
                    {"reason": "rehomed_with_settled_credit"},
                ):
                    continue
                detail = _link_replacement(base.detail, base.id)
                if target_acc_id != base.account_id:
                    detail.setdefault("depository_account_id", base.account_id)
                parsed_like = ParsedEvent(
                    account_key="",
                    instrument_key="",
                    event_type=base.event_type,
                    trade_date=base.trade_date,
                    settle_date=base.settle_date,
                    quantity=base.quantity,
                    price=base.price,
                    amount=base.amount,
                    fees=base.fees,
                    currency=base.currency,
                    dedup_key=base.dedup_key,
                    occurrence_index=base.occurrence_index,
                )
                _append_event(
                    parsed_like,
                    target_acc_id,
                    base.instrument_id,
                    quantity=abs(base.quantity),
                    amount=base.amount,
                    detail=detail,
                    source_kind=base.source_kind,
                    event_import_id=base.import_file_id,
                )

        for snap in preview.snapshots:
            if snap.account_key in secondary_joint_keys:
                continue
            acc_id = account_ids[snap.account_key]
            inst_id = instrument_ids[snap.instrument_key]
            inst_obj = preview.instruments[snap.instrument_key]
            eff_pan = account_pans.get(snap.account_key)

            snap_acc_id = acc_id
            if eff_pan and not _has_active_history(conn, acc_id, inst_id):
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
                    import_file_id, account_id, instrument_id, as_of,
                    reported_units, reported_value, source_kind
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    import_file_id,
                    snap_acc_id,
                    inst_id,
                    snap.as_of.isoformat(),
                    str(snap.reported_units),
                    str(snap.reported_value) if snap.reported_value is not None else None,
                    preview.source_kind,
                ),
            )
            inserted_snaps += 1

    config.ensure_dirs()
    raw_dest = config.imports_dir / preview.file_sha256
    if not raw_dest.exists():
        raw_dest.write_bytes(raw_bytes)

    return ImportResult(
        import_file_id=import_file_id,
        file_sha256=preview.file_sha256,
        already_imported=False,
        inserted_events=inserted_events,
        skipped_duplicates=skipped_dups,
        inserted_snapshots=inserted_snaps,
        warnings=preview.warnings,
        settled_events=settled_events,
        settled_stored_rows=settled_stored_rows,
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
        self._committed: dict[int, bool] = {}
        self._links: dict[int, dict[int, list[sqlite3.Row]]] = {}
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

    def committed(self, import_file_id: object) -> bool:
        key = int(import_file_id)  # type: ignore[arg-type]
        if key not in self._committed:
            row = self.conn.execute("SELECT status FROM import_files WHERE id = ?", (key,)).fetchone()
            self._committed[key] = row is not None and row["status"] == "committed"
        return self._committed[key]

    def linked(self, import_file_id: object, target_id: int) -> list[sqlite3.Row]:
        """Rows of the import that record `replaces_event_id = target_id`."""
        key = int(import_file_id)  # type: ignore[arg-type]
        if key not in self._links:
            links: dict[int, list[sqlite3.Row]] = {}
            for r in self.conn.execute(
                """
                SELECT *, json_extract(detail, '$.replaces_event_id') AS replaces_id
                FROM ledger_events
                WHERE import_file_id = ? AND event_type != 'REVERSAL'
                  AND json_extract(detail, '$.replaces_event_id') IS NOT NULL
                ORDER BY id ASC
                """,
                (key,),
            ):
                links.setdefault(int(r["replaces_id"]), []).append(r)
            self._links[key] = links
        return self._links[key].get(target_id, [])

    def owner_pan(self, account_id: int) -> str | None:
        if account_id not in self._owner_pan:
            row = self.conn.execute(
                "SELECT owner_pan FROM accounts WHERE id = ?", (account_id,)
            ).fetchone()
            self._owner_pan[account_id] = row["owner_pan"] if row is not None else None
        return self._owner_pan[account_id]


def _replacing_rows(
    lookups: _UndoLookups, target: sqlite3.Row, replacing_reversal: sqlite3.Row
) -> list[sqlite3.Row]:
    """Rows of the replacing import that took `target`'s place when it was reversed."""
    conn = lookups.conn
    rev_detail = _detail_of(replacing_reversal)
    repl_id = rev_detail.get("replacement_event_id")
    if repl_id is not None:
        return conn.execute("SELECT * FROM ledger_events WHERE id = ?", (repl_id,)).fetchall()
    by_import = replacing_reversal["import_file_id"]
    linked = lookups.linked(by_import, int(target["id"]))
    if linked or "reason" in rev_detail or _is_opening_only(_detail_of(target)):
        return linked
    # A replacement committed before links were recorded: `commit_import` appends the
    # conflict's REVERSAL right before inserting the row that replaces it.
    return conn.execute(
        """
        SELECT * FROM ledger_events
        WHERE import_file_id = ? AND event_type != 'REVERSAL' AND id > ?
        ORDER BY id ASC LIMIT 1
        """,
        (by_import, int(replacing_reversal["id"])),
    ).fetchall()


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


def _still_replaced_by(
    lookups: _UndoLookups, row: sqlite3.Row, undone_import_id: int, target: sqlite3.Row
) -> tuple[int, int] | None:
    """Follow `row` (a replacement made by the import being undone) to its current form.

    The walk follows user edits and copies restored by earlier undos. If the current form
    was replaced by a later, still-committed import Y whose replacing row would also have
    matched `target` on import, return (Y, that row's id). Otherwise nothing live stands in
    for `target`: return None.
    """
    conn = lookups.conn
    seen: set[int] = set()
    current: sqlite3.Row | None = row
    while current is not None and int(current["id"]) not in seen:
        seen.add(int(current["id"]))
        rev = conn.execute(
            """
            SELECT * FROM ledger_events
            WHERE event_type = 'REVERSAL' AND related_event_id = ?
            ORDER BY id ASC LIMIT 1
            """,
            (int(current["id"]),),
        ).fetchone()
        if rev is None:
            return None
        # A copy restored by an earlier undo is the event's current form.
        restored_copy = conn.execute(
            """
            SELECT * FROM ledger_events
            WHERE source_kind = ? AND account_id = ? AND dedup_key = ?
              AND json_extract(detail, '$.restored_from') = ?
            ORDER BY id ASC LIMIT 1
            """,
            (current["source_kind"], current["account_id"], current["dedup_key"], int(current["id"])),
        ).fetchone()
        if restored_copy is not None:
            current = restored_copy
            continue
        rev_detail = _detail_of(rev)
        if rev_detail.get("user_edited"):
            current = conn.execute(
                """
                SELECT * FROM ledger_events
                WHERE related_event_id = ? AND event_type != 'REVERSAL'
                  AND source_kind = 'manual_edit'
                ORDER BY id ASC LIMIT 1
                """,
                (int(current["id"]),),
            ).fetchone()
            continue
        by_import = rev_detail.get("replaced_by_import_file_id")
        if by_import is None or int(by_import) == undone_import_id:
            return None
        if not lookups.committed(by_import):
            return None
        repl = _replacing_rows(lookups, current, rev)
        if not repl:
            return int(by_import), 0
        for y_row in repl:
            if _would_conflict(lookups, y_row, target):
                return int(by_import), int(y_row["id"])
        return None
    return None


def _same_trade_in_other_import(
    lookups: _UndoLookups, target: sqlite3.Row, undone_import_id: int, replaced_at: int
) -> tuple[int, int] | None:
    """A live row of another committed import carrying `target`'s trade id, if any.

    Same account, instrument, trade date and event type, and the same broker trade id,
    added with `replace_existing` after `target` was replaced (row id above
    `replaced_at`): that row is the same trade, and its import chose to replace whatever
    stood for it, so restoring `target` next to it would count it twice. Rows the user
    kept next to an existing one (keep_both), or that sat next to `target` before, are the
    user's choice and do not count.
    """
    trade_id = str(_detail_of(target).get("trade_id") or "").strip()
    if not trade_id:
        return None
    excluded = {undone_import_id}
    if target["import_file_id"] is not None:
        excluded.add(int(target["import_file_id"]))
    rows = lookups.conn.execute(
        """
        SELECT * FROM ledger_events le
        WHERE le.account_id = ? AND le.instrument_id = ? AND le.trade_date = ?
          AND le.event_type = ? AND le.import_file_id IS NOT NULL AND le.id > ?
          AND json_extract(le.detail, '$.replaces_event_id') IS NOT NULL
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        ORDER BY le.id ASC
        """,
        (
            target["account_id"],
            target["instrument_id"],
            target["trade_date"],
            target["event_type"],
            replaced_at,
        ),
    ).fetchall()
    for r in rows:
        by_import = int(r["import_file_id"])
        if by_import in excluded or not lookups.committed(by_import):
            continue
        if str(_detail_of(r).get("trade_id") or "").strip() == trade_id:
            return by_import, int(r["id"])
    return None


def _restore_replaced_events(conn: sqlite3.Connection, import_file_id: int, now: str) -> int:
    """Re-append the events that `import_file_id` reversed when it was last committed.

    `commit_import` reverses older events in two cases: a conflict resolved with
    `replace_existing`, and demat opening balances superseded by real transactions. Those
    REVERSAL rows carry this import's id and `replaced_by_import_file_id` in `detail`.
    The ledger is append-only, so a replaced event cannot be "un-reversed"; instead a copy
    is appended with the original `import_file_id`, `source_kind` and `dedup_key`, the next
    free `occurrence_index`, and `restored_from` in `detail`. Must run inside a write
    transaction, after this import's own events have been reversed.

    The copy also records `restored_root` (the first row's id) so the engine and conflict
    detection keep its original position among same-day events.

    Only reversals made by the import's latest commit count: their ids are above the
    `ledger_id_floor` stored in `import_files.summary` when the file was (re)committed
    after being undone (a forced re-parse of a still-committed file keeps the floor).
    An event is not restored when:
    - it was already restored once (so undoing twice is a no-op, and a restored copy the
      user later deleted stays deleted);
    - its own import has since been undone (undo A, then undo B, must not bring A back);
    - an event with the same dedup identity, other than a restored copy or a row of this
      import, was added after the replacement and is still active, was deleted/edited by
      the user, or was itself replaced by this import (e.g. its file was imported again
      meanwhile, or an earlier, already undone commit of a file without a floor).

    The result must equal never having imported this batch, so a restored event that
    another committed import still replaces stays replaced: it is appended and immediately
    reversed on behalf of that import, so undoing that import later brings it back. This
    covers (a) a later import Y that replaced this import's replacement row (followed
    through user edits and earlier restored copies), when Y's row would also have matched
    the restored event on import (same identity, or a same-day / cross-source conflict
    with compatible trade ids); and (b) an opening balance whose account and instrument
    still have real transactions from another committed import. Conversely, a restored
    real trade supersedes opening balances active on its account and instrument, as
    `commit_import` does. A restored event with a broker trade id also stays replaced when
    another committed import has a live same-day row with that trade id. Otherwise later
    imports are not re-run: a restored event is not re-matched against rows that later
    imports added, whether as new rows or as replacements of other events.

    Returns the number of events that are active again (restore-then-reverse rows are not
    counted).
    """
    replaced = conn.execute(
        """
        SELECT rev.id AS replacing_reversal_id, le.*
        FROM ledger_events rev
        JOIN ledger_events le ON le.id = rev.related_event_id
        JOIN import_files f ON f.id = rev.import_file_id
        WHERE rev.event_type = 'REVERSAL' AND rev.import_file_id = ?
          AND json_extract(rev.detail, '$.replaced_by_import_file_id') = ?
          AND rev.id > IFNULL(json_extract(f.summary, '$.ledger_id_floor'), 0)
          AND le.event_type != 'REVERSAL'
        ORDER BY rev.id ASC
        """,
        (import_file_id, import_file_id),
    ).fetchall()

    lookups = _UndoLookups(conn)
    # A re-homed depository debit is a live replacement of a target attributed to the depository
    # import, so it is not in this import's own rows above. Look for these active replacements once
    # (one scan, not one query per restored event) and reverse them before restoring their target on
    # the demat account.
    stale_by_target: dict[int, list[int]] = {}
    if replaced:
        for r in conn.execute(
            """
            SELECT le.id, json_extract(le.detail, '$.replaces_event_id') AS replaces_id
            FROM ledger_events le
            WHERE le.event_type != 'REVERSAL'
              AND json_extract(le.detail, '$.replaces_event_id') IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1 FROM ledger_events rev
                  WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
              )
            ORDER BY le.id ASC
            """
        ).fetchall():
            replaces_id = r["replaces_id"]
            if isinstance(replaces_id, int):
                stale_by_target.setdefault(replaces_id, []).append(int(r["id"]))
    restored = 0
    for t in replaced:
        target_id = int(t["id"])
        replacing_rev_id = int(t["replacing_reversal_id"])
        for stale_id in stale_by_target.pop(target_id, []):
            _append_reversal_for_event(
                conn,
                stale_id,
                import_file_id,
                now,
                {"reason": "rehoming_superseded_by_undo"},
            )
        if conn.execute(
            """
            SELECT 1 FROM ledger_events
            WHERE source_kind = ? AND account_id = ? AND dedup_key = ?
              AND json_extract(detail, '$.restored_from') = ?
            LIMIT 1
            """,
            (t["source_kind"], t["account_id"], t["dedup_key"], target_id),
        ).fetchone() is not None:
            continue

        origin_import_id = t["import_file_id"]
        if origin_import_id is not None:
            if int(origin_import_id) == import_file_id:
                continue
            if not lookups.committed(origin_import_id):
                continue

        if conn.execute(
            """
            SELECT 1 FROM ledger_events le
            WHERE le.source_kind = ? AND le.account_id = ? AND le.dedup_key = ?
              AND le.id > ? AND le.event_type != 'REVERSAL'
              AND json_extract(le.detail, '$.restored_from') IS NULL
              AND IFNULL(le.import_file_id, -1) != ?
              AND (
                  NOT EXISTS (
                      SELECT 1 FROM ledger_events rev
                      WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
                  )
                  OR EXISTS (
                      SELECT 1 FROM ledger_events rev
                      WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
                        AND (
                            json_extract(rev.detail, '$.user_deleted') = 1
                            OR json_extract(rev.detail, '$.user_edited') = 1
                            OR (
                                rev.import_file_id = ?
                                AND json_extract(rev.detail, '$.replaced_by_import_file_id') = ?
                            )
                        )
                  )
              )
            LIMIT 1
            """,
            (
                t["source_kind"],
                t["account_id"],
                t["dedup_key"],
                replacing_rev_id,
                import_file_id,
                import_file_id,
                import_file_id,
            ),
        ).fetchone() is not None:
            continue

        replacing_rev = conn.execute(
            "SELECT * FROM ledger_events WHERE id = ?", (replacing_rev_id,)
        ).fetchone()
        still_replaced: tuple[int, int] | None = None
        for repl in _replacing_rows(lookups, t, replacing_rev):
            still_replaced = _still_replaced_by(lookups, repl, import_file_id, t)
            if still_replaced is not None:
                break
        if still_replaced is None:
            still_replaced = _same_trade_in_other_import(lookups, t, import_file_id, replacing_rev_id)

        detail = _detail_of(t)
        new_detail = {
            **detail,
            "restored_from": target_id,
            "restored_by_undo_of_import_file_id": import_file_id,
            # Original position among same-day events, kept through copies of copies.
            "restored_root": detail.get("restored_root", target_id),
        }
        new_detail.pop("replaces_event_id", None)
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

        if still_replaced is not None:
            by_import, by_event = still_replaced
            extra: dict[str, object] = {"reason": "still_replaced_after_undo"}
            if by_event:
                extra["replacement_event_id"] = by_event
            _append_reversal_for_event(conn, new_id, by_import, now, extra)
            continue

        opening_only = t["event_type"] == "OPENING_LOT" and _is_opening_only(detail)
        pair = (int(t["account_id"]), int(t["instrument_id"]))
        if opening_only:
            lookups.opening_pairs.add(pair)
            excluded = [import_file_id] + ([int(origin_import_id)] if origin_import_id is not None else [])
            placeholders = ",".join("?" for _ in excluded)
            still_superseded_by = conn.execute(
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
                (t["account_id"], t["instrument_id"], *excluded),
            ).fetchone()[0]
            if still_superseded_by is not None:
                _append_reversal_for_event(
                    conn,
                    new_id,
                    int(still_superseded_by),
                    now,
                    {"reason": "still_superseded_after_undo"},
                )
                continue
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

        restored += 1
    return restored


def reverse_import(conn: sqlite3.Connection, import_file_id: int) -> ReverseImportResult:
    """Undo an import batch in one transaction (append-only; never deletes ledger rows).

    Appends REVERSAL events for every active event of the batch, then restores the older
    events the batch replaced or superseded (see `_restore_replaced_events`), drops the
    batch's statement snapshots and marks it reversed. Undoing a batch that is already
    reversed writes nothing.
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

        restored_count = _restore_replaced_events(conn, import_file_id, now)

        conn.execute(
            "DELETE FROM statement_snapshots WHERE import_file_id = ?",
            (import_file_id,),
        )
        conn.execute(
            "UPDATE import_files SET status = 'reversed' WHERE id = ?",
            (import_file_id,),
        )
    return ReverseImportResult(
        import_file_id=import_file_id,
        reversed_events=reversed_count,
        restored_events=restored_count,
    )
