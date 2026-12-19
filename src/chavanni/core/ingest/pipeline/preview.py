"""Import preview, statement parsing and depository preview handling."""

from __future__ import annotations

import dataclasses
import hashlib
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime
from decimal import Decimal

from chavanni.core.clock import today_ist
from chavanni.core.config import Config
from chavanni.core.export_format import (
    EXPORT_SOURCE_KIND,
    LEDGER_CSV_SPREADSHEET_MESSAGE,
    looks_like_exported_ledger_csv,
)
from chavanni.core.ingest.depository import (
    QUESTION_CREDIT,
    IncomingRow,
    LiveState,
    capture_state,
    depository_event_identity,
    group_question_kind,
    group_reason,
    qty_text,
    snapshot_without_rows,
    trade_text,
)
from chavanni.core.ingest.models import (
    DepositoryGroupPreview,
    DiffEvent,
    GroupSnapshot,
    ImportPreview,
    IngestionError,
    ParsedSnapshot,
    ParsedStatement,
    PasswordRequiredError,
    SettledDepositoryRow,
    UnconfirmedAccount,
)
from chavanni.core.ingest.parsers.cas_pdf import parse_cas_pdf
from chavanni.core.ingest.parsers.cdsl_dpc9 import parse_cdsl_csv, parse_cdsl_dpc9
from chavanni.core.ingest.parsers.chavanni_csv import parse_chavanni_csv
from chavanni.core.ingest.parsers.zerodha import parse_zerodha_tradebook
from chavanni.core.ingest.pipeline.commit import (
    _import_transaction,
)
from chavanni.core.ingest.pipeline.common import (
    MAX_UPLOAD_BYTES,
    ZERO_DEC,
    _active_events_for_dedup,
    _clean_confirmations,
    _covering_folio_duplicates,
    _cross_source_conflicts,
    _find_existing_instrument,
    _is_depository_event,
    _resolve_account,
    _RunOutcome,
    _same_day_conflicts,
    _user_suppressed_count_for_dedup,
)
from chavanni.core.ledger.mutations import (
    list_ignored_instruments,
    match_ignored_instrument,
)
from chavanni.core.ledger.quality import (
    statement_display_amount,
)
from chavanni.core.ledger.settlement import (
    is_depository_row,
)
from chavanni.core.ledger_export import (
    build_export_preview,
    is_export_zip,
    parse_ledger_export,
)
from chavanni.core.log_redaction import redact_pans
from chavanni.core.secrets import get_secret, list_secret_names
from chavanni.core.tax.bonus_stripping import statement_bonus_preview_messages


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

