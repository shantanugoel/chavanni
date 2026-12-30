"""Import preview, statement parsing and depository preview handling."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping
from datetime import UTC, date, datetime
from decimal import (
    ROUND_HALF_UP,
    Decimal,
    DecimalException,
    InvalidOperation,
    Underflow,
    localcontext,
)

from chavanni.core.account_labels import account_label as format_account_label
from chavanni.core.clock import today_ist
from chavanni.core.config import Config
from chavanni.core.export_format import (
    EXPORT_SOURCE_KIND,
    LEDGER_CSV_SPREADSHEET_MESSAGE,
    looks_like_exported_ledger_csv,
)
from chavanni.core.ingest import parsers as parser_registry
from chavanni.core.ingest.accounts import clean_account_overrides, clean_confirmations
from chavanni.core.ingest.conflicts import (
    active_ledger_fingerprint,
    incoming_fingerprint,
    parsed_event_partners,
)
from chavanni.core.ingest.depository import (
    QUESTION_CREDIT,
    IncomingRow,
    LiveState,
    capture_state,
    depository_event_identity,
    group_question_kind,
    group_reason,
    load_accounts,
    own_demat_credit_sources,
    own_demat_held_units,
    own_demat_question_reason,
    snapshot_without_rows,
    trade_text,
)
from chavanni.core.ingest.file_guidance import unknown_file_error
from chavanni.core.ingest.instrument_kind import kind_for_isin
from chavanni.core.ingest.models import (
    MAX_FIELD_CHARS,
    ChildBusyError,
    ChildTimeoutError,
    DepositoryGroupPreview,
    DiffEvent,
    GroupSnapshot,
    ImportPreview,
    IngestionError,
    ParsedEvent,
    ParsedInstrument,
    ParsedSnapshot,
    ParsedStatement,
    PasswordRequiredError,
    SettledDepositoryRow,
    UnconfirmedAccount,
    compute_dedup_key,
)
from chavanni.core.ingest.parsers import mapped
from chavanni.core.ingest.parsers.schwab import SCHWAB_SOURCE_KINDS
from chavanni.core.ingest.pipeline.commit import (
    _import_transaction,
)
from chavanni.core.ingest.pipeline.common import (
    CHAVANNI_CSV_SOURCE,
    MAPPED_SOURCE,
    MAX_UPLOAD_BYTES,
    STATEMENT_V1_SOURCE,
    ZERO_DEC,
    _active_events_for_dedup_all_sources,
    _best_conflict_assignment,
    _covering_folio_duplicates,
    _cross_source_conflicts,
    _depository_copies,
    _find_existing_instrument,
    _is_depository_event,
    _RunOutcome,
    _same_day_conflicts,
    _same_dedup_conflict_from_other_source,
    _stored_dedup_keys,
    _suppressed_count_for_dedup,
    _user_suppressed_count_for_dedup,
    cancelled_rows_text,
    dedup_sources,
    edited_cancelled_rows_text,
    edited_rows_cancelled_by_statement,
    number_repeated_rows,
    rows_cancelled_by_statement,
)
from chavanni.core.ledger.action_notes import share_action_statement_notes
from chavanni.core.ledger.cash import CASH_LEDGER_KINDS, FIXED_DEPOSIT_KIND
from chavanni.core.ledger.fixed_deposits import (
    deposit_dedup_key,
    deposit_identity,
    deposit_terms,
    fd_event_basis,
    find_ignored_deposit_id,
    new_deposit_basis,
)
from chavanni.core.ledger.fmv_2018 import listed_fmv_for_isin
from chavanni.core.ledger.isin_history import link_resolution
from chavanni.core.ledger.models import (
    Ledger,
    MatchedMove,
    ReplayResult,
    is_etf_instrument,
    moves_by_credit,
)
from chavanni.core.ledger.mutations import (
    list_ignored_instruments,
    match_ignored_instrument,
    number_range_problem,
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
from chavanni.core.log_redaction import redact_text
from chavanni.core.number_format import format_inr, format_units
from chavanni.core.secrets import get_secret, list_secret_names
from chavanni.core.tax.bonus_stripping import statement_bonus_preview_messages


def _with_corporate_action_counterparts(conn: sqlite3.Connection, ids: set[int]) -> set[int]:
    """Include both sides of any live merger/demerger touching these instruments."""
    out = {int(i) for i in ids}
    changed = True
    while changed and out:
        changed = False
        part = sorted(out)
        marks = ",".join("?" * len(part))
        for r in conn.execute(
            f"""
            SELECT instrument_id, new_instrument_id FROM corporate_actions
            WHERE retired_at IS NULL
              AND (instrument_id IN ({marks}) OR new_instrument_id IN ({marks}))
            """,
            (*part, *part),
        ):
            for value in (r["instrument_id"], r["new_instrument_id"]):
                if value is not None and int(value) not in out:
                    out.add(int(value))
                    changed = True
    return out

def _format_mismatch_error(parser: str, exc: IngestionError) -> bool:
    """True when a parser's failure means the file is not that format at all."""
    msg = str(exc)
    if parser == "chavanni_csv":
        return msg.startswith(
            (
                "Chavanni CSV missing required 'trade_date' column.",
                "Chavanni CSV must contain at least one of 'name', 'ticker', or 'isin'.",
                "Chavanni CSV is not valid UTF-8 text.",
                "Chavanni CSV missing the 'event_type' column.",
            )
        )
    if parser == "zerodha":
        return msg.startswith(
            (
                "Zerodha tradebook header row not found",
                "Could not read Zerodha XLSX file:",
                "Legacy .xls format is not supported directly",
                "Zerodha tradebook file is empty.",
            )
        )
    if parser == "cas_pdf":
        return msg.startswith("Could not parse CAS PDF:")
    return False


def _refuse_long_names(stmt: ParsedStatement) -> None:
    """Names, symbols and account labels are repeated for every row of a preview (#168)."""
    for item in (*stmt.instruments.values(), *stmt.accounts):
        for field in dataclasses.fields(item):
            value = getattr(item, field.name)
            texts = value if isinstance(value, tuple) else (value,)
            if any(isinstance(text, str) and len(text) > MAX_FIELD_CHARS for text in texts):
                raise IngestionError(
                    f"A name, symbol or account in this file has more than {MAX_FIELD_CHARS} "
                    "characters. Shorten it and try again."
                )


def _refuse_out_of_range_numbers(stmt: ParsedStatement) -> None:
    """Refuse a number the ledger export can't read back; once saved, undo can't remove its row."""

    def check(label: str, value: Decimal, instrument_key: str, on: date) -> None:
        problem = number_range_problem(value)
        if problem is None:
            return
        inst = stmt.instruments.get(instrument_key)
        raise IngestionError(
            f"The {label} for {inst.name if inst else instrument_key} on {on.isoformat()} "
            f"{problem}. Check that row in the file and try again. Nothing was saved."
        )

    for ev in (*stmt.events, *stmt.cancelled):
        numbers = [
            ("quantity", ev.quantity),
            ("price", ev.price),
            ("amount", ev.amount),
            ("fees", ev.fees),
        ]
        # CAS keeps STT apart from fees.
        if ev.detail.get("stt"):
            numbers.append(("STT", Decimal(str(ev.detail["stt"]))))
        for label, value in numbers:
            check(label, value, ev.instrument_key, ev.trade_date)
    for snap in stmt.snapshots:
        check("reported units", snap.reported_units, snap.instrument_key, snap.as_of)
        if snap.reported_value is not None:
            check("reported value", snap.reported_value, snap.instrument_key, snap.as_of)


def _refuse_blank_isin_beside_isin(
    conn: sqlite3.Connection,
    instruments: Mapping[str, ParsedInstrument],
    unsettled: Iterable[str],
) -> None:
    """Refuse rows that would become a second share beside rows of the same symbol with an ISIN.

    The ISIN is not filled in for them: one match in a file is no proof, as a split changes it.
    """
    from chavanni.core.ledger.isin_history import stored_instrument_row_by_isin
    from chavanni.core.ledger.listing import _normalize_ticker
    from chavanni.core.ledger.models import normalize_currency

    def _shares(inst: ParsedInstrument) -> list[tuple[str, str, str]]:
        kind = "equity" if inst.kind == "etf" else inst.kind
        currency = normalize_currency(inst.currency)
        symbols = map(_normalize_ticker, (inst.ticker, *inst.other_tickers))
        return [(symbol, kind, currency) for symbol in symbols if symbol]

    isins: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    codes_with_isin: set[str] = set()
    for inst in instruments.values():
        if not inst.isin:
            continue
        for share in _shares(inst):
            isins[share].add(inst.isin.strip().upper())
        if inst.amfi_code:
            # A saved share never gains a code, so it must have this one already.
            stored = stored_instrument_row_by_isin(conn, inst.isin)
            if stored is None or stored["amfi_code"] == inst.amfi_code:
                codes_with_isin.add(inst.amfi_code)
    refused: dict[str, set[str]] = defaultdict(set)
    for key in unsettled:
        inst = instruments[key]
        if inst.isin or inst.different_share:
            continue
        beside = {share[0]: isins[share] for share in _shares(inst) if share in isins}
        if not beside:
            continue
        saved = _find_existing_instrument(conn, inst)
        # An AMFI code that a share with an ISIN has puts these rows on that share.
        if inst.amfi_code and (
            inst.amfi_code in codes_with_isin or (saved is not None and saved["isin"])
        ):
            continue
        # Rows that go to a saved share without an ISIN split off nothing new, as long as every
        # ISIN beside them has its own share already.
        if (
            saved is not None
            and not saved["isin"]
            and all(
                stored_instrument_row_by_isin(conn, isin) is not None
                for found in beside.values()
                for isin in found
            )
        ):
            continue
        for symbol, found in beside.items():
            refused[symbol] |= found
    if refused:
        named = "; ".join(f"{t} ({', '.join(sorted(v))})" for t, v in sorted(refused.items()))
        raise IngestionError(
            f"Rows without an ISIN have the same symbol as rows with one: {named}. Nothing was "
            "saved. Fill in the ISIN on those rows (the one that applied on the trade date) and "
            "import the file again. If you already imported these trades, undo that import first, "
            "or they will be counted twice."
        )


def detect_and_parse(
    raw_bytes: bytes,
    filename: str,
    *,
    password: str | None = None,
    source_kind: str | None = None,
    mapping: Mapping[str, object] | None = None,
    recipe_id: str | None = None,
    conn: sqlite3.Connection | None = None,
) -> ParsedStatement:
    """Detect statement format from explicit override or extension/content and parse."""
    try:
        with localcontext() as ctx:
            # Fail at the first sum on a number such as 1e999999, before it is written out in full
            # for a dedup key, and never let a tiny one quietly become zero.
            ctx.Emax, ctx.Emin = 1024, -1024
            ctx.traps[Underflow] = True
            stmt = _detect_and_parse(
                raw_bytes,
                filename,
                password=password,
                source_kind=source_kind,
                mapping=mapping,
                recipe_id=recipe_id,
                conn=conn,
            )
    except DecimalException as exc:
        raise IngestionError(
            "A number in this file can't be read or is out of range. Check its quantities, prices "
            "and amounts and try again. Nothing was saved."
        ) from exc
    _refuse_long_names(stmt)
    _refuse_out_of_range_numbers(stmt)
    return stmt


def _detect_and_parse(
    raw_bytes: bytes,
    filename: str,
    *,
    password: str | None,
    source_kind: str | None,
    mapping: Mapping[str, object] | None,
    recipe_id: str | None,
    conn: sqlite3.Connection | None,
) -> ParsedStatement:
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise IngestionError(f"File exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB upload cap.")
    if not raw_bytes:
        raise IngestionError("Uploaded file is empty.")
    if looks_like_exported_ledger_csv(raw_bytes):
        raise IngestionError(LEDGER_CSV_SPREADSHEET_MESSAGE)
    if mapping is not None:
        detection = parser_registry.Detection(mapped.NAME, "column mapping supplied", 1.0)
        context = mapped.MappingParseContext(
            conn=conn,
            mapping=mapping,
        )
        return parser_registry.parse(
            detection,
            raw_bytes,
            filename,
            password=password,
            source_kind=source_kind,
            context=context,
        )
    if recipe_id is not None:
        if conn is None:
            raise IngestionError("Cannot apply a broker recipe without a database connection.")
        res = mapped.parse_with_saved_mapping_or_recipe(
            conn, raw_bytes, filename, recipe_id=recipe_id
        )
        assert res is not None
        return res
    unknown_exc: IngestionError | None = None
    try:
        detection = parser_registry.detect(raw_bytes, filename, source_kind)
    except (ChildBusyError, ChildTimeoutError):
        raise
    except IngestionError as exc:
        if str(exc).startswith("Unsupported source_kind"):
            raise
        unknown_exc = unknown_file_error(raw_bytes, filename, conn, password)
        detection = None
    if detection is not None:
        try:
            return parser_registry.parse(
                detection,
                raw_bytes,
                filename,
                password=password,
                source_kind=source_kind,
            )
        except PasswordRequiredError:
            raise
        except IngestionError as exc:
            if _format_mismatch_error(detection.parser, exc):
                unknown_exc = unknown_file_error(raw_bytes, filename, conn, password)
            else:
                raise
    assert unknown_exc is not None
    if conn is not None and source_kind is None:
        saved_or_recipe = mapped.parse_with_saved_mapping_or_recipe(conn, raw_bytes, filename)
        if saved_or_recipe is not None:
            return saved_or_recipe
    raise unknown_exc


def _same_decimal(a: object, b: object) -> bool:
    try:
        return Decimal(str(a)) == Decimal(str(b))
    except InvalidOperation:
        return str(a).strip() == str(b).strip()


def _epf_duplicate_reason(
    conn: sqlite3.Connection, ev: ParsedEvent, held_id: int, base_reason: str
) -> str:
    """A duplicate EPF row that carries a split says what happens to it and how to add it."""
    detail = ev.detail if isinstance(ev.detail, dict) else {}
    split_keys = [
        key
        for key in ("employee_amount", "employer_amount")
        if str(detail.get(key) or "").strip()
    ]
    has_taxable = str(detail.get("taxable_corpus") or "").strip() != ""
    foreign_div_keys = (
        [
            key
            for key in ("foreign_tax_withheld", "dividend_tax_date", "dividend_tax_country")
            if str(detail.get(key) or "").strip()
        ]
        if ev.event_type == "DIVIDEND"
        else []
    )
    rsu_detail_keys = (
        [
            key
            for key in (
                "vested_shares",
                "withheld_shares",
                "salary_tax_withheld",
                "employer_tax_inr_per_share",
                "grant_number",
                "vest_date",
                "vest_period",
            )
            if str(detail.get(key) or "").strip()
        ]
        if ev.event_type == "RSU_VEST"
        else []
    )
    if not split_keys and not has_taxable and not foreign_div_keys and not rsu_detail_keys:
        return base_reason
    row = conn.execute("SELECT detail FROM ledger_events WHERE id = ?", (held_id,)).fetchone()
    try:
        existing = json.loads(str(row["detail"] or "{}")) if row is not None else {}
    except json.JSONDecodeError:
        existing = {}
    if not isinstance(existing, dict):
        existing = {}
    notes: list[str] = []
    if split_keys:
        same = all(
            key in existing and _same_decimal(existing.get(key), detail.get(key))
            for key in split_keys
        )
        if same:
            notes.append("The employee and employer split matches the saved contribution.")
        else:
            verb = "change" if any(k in existing for k in split_keys) else "add"
            notes.append(
                "The employee and employer split in this file won't be saved because this "
                "contribution is already in your ledger. Edit the contribution under "
                f"Holdings → Ledger events to {verb} the split."
            )
    if has_taxable:
        same_tax = "taxable_corpus" in existing and _same_decimal(
            existing.get("taxable_corpus"), detail.get("taxable_corpus")
        )
        if same_tax:
            notes.append("The taxable-corpus part matches the saved opening balance.")
        else:
            verb = "change" if "taxable_corpus" in existing else "add"
            notes.append(
                "The taxable-corpus part in this file won't be saved because this opening "
                "balance is already in your ledger. Edit the opening balance under "
                f"Holdings → Ledger events to {verb} it."
            )
    if foreign_div_keys:
        same_div = True
        for key in foreign_div_keys:
            if key not in existing:
                same_div = False
                break
            if key == "foreign_tax_withheld":
                if not _same_decimal(existing.get(key), detail.get(key)):
                    same_div = False
                    break
            else:
                if str(existing.get(key) or "").strip() != str(detail.get(key) or "").strip():
                    same_div = False
                    break
        if same_div:
            notes.append("The foreign tax withheld details match the saved dividend.")
        else:
            verb = (
                "change"
                if any(
                    k in existing
                    for k in ("foreign_tax_withheld", "dividend_tax_date", "dividend_tax_country")
                )
                else "add"
            )
            notes.append(
                "The foreign tax withheld details in this file won't be saved because this "
                "dividend is already in your ledger. Edit the dividend under "
                f"Holdings → Ledger events to {verb} them."
            )
    if rsu_detail_keys:
        rsu_decimal_keys = {
            "vested_shares",
            "withheld_shares",
            "salary_tax_withheld",
            "employer_tax_inr_per_share",
        }
        same_rsu = True
        for key in rsu_detail_keys:
            if key not in existing:
                same_rsu = False
                break
            if key in rsu_decimal_keys:
                if not _same_decimal(existing.get(key), detail.get(key)):
                    same_rsu = False
                    break
            else:
                if str(existing.get(key) or "").strip() != str(detail.get(key) or "").strip():
                    same_rsu = False
                    break
        if same_rsu:
            notes.append("The RSU vest details match the saved vest.")
        else:
            verb = (
                "change"
                if any(k in existing for k in rsu_detail_keys)
                else "add"
            )
            notes.append(
                "The RSU vest details in this file won't be saved because this vest is already "
                "in your ledger. Edit the vest under Holdings → Ledger events to "
                f"{verb} them."
            )
    return f"Duplicate: {base_reason[0].lower() + base_reason[1:]} {' '.join(notes)}"


def _conflict_was_skipped(
    conn: sqlite3.Connection,
    *,
    pan: str,
    account_identity: tuple[str, str, str],
    incoming_fp: str,
    clashing_ids: list[int],
) -> bool:
    kind, institution, external_id = account_identity
    stored = {
        str(r[0])
        for r in conn.execute(
            """
            SELECT sc.ledger_fingerprint
            FROM skipped_conflicts sc
            JOIN import_files f ON f.id = sc.import_file_id AND f.status = 'committed'
            WHERE sc.pan = ? AND sc.account_kind = ? AND sc.account_institution = ?
              AND sc.account_external_id = ? AND sc.incoming_fingerprint = ?
            """,
            (pan, kind, institution, external_id, incoming_fp),
        )
    }
    if not stored:
        return False
    current: list[str] = []
    for event_id in sorted(set(int(i) for i in clashing_ids)):
        found = active_ledger_fingerprint(conn, event_id)
        if found is None:
            return False
        current.append(found[0])
    return bool(current) and set(current) <= stored


_KIND_LABELS = {
    "custom": "a custom asset",
    "equity": "a share",
    "etf": "an ETF",
    "mutual_fund": "a mutual fund",
    "sgb": "an SGB",
    "epf": "EPF",
    "ppf": "PPF",
    FIXED_DEPOSIT_KIND: "Fixed Deposit",
    "nps": "NPS",
    "benchmark": "a benchmark",
}


def _saved_amount(row: sqlite3.Row) -> str:
    """A saved row's amount in its own currency, with paise or cents."""
    amount = Decimal(str(row["amount"]))
    if row["currency"] == "INR":
        return format_inr(amount, 2)
    return f"${amount.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):,}"


def _kind_label(kind: str) -> str:
    return _KIND_LABELS.get(str(kind or "").strip().lower(), str(kind or ""))


def _known_app_kind(conn: sqlite3.Connection, inst: object) -> str | None:
    """Kind of a share, ETF or fund in the app's own lists that a file calls a custom asset."""
    isin = str(getattr(inst, "isin", "") or "").strip().upper()
    if not isin:
        return None
    name = str(getattr(inst, "name", "") or "")
    ticker = str(getattr(inst, "ticker", "") or "")
    etf_like = "ETF" in name.upper() or "BEES" in name.upper()
    if not etf_like:
        etf_like = is_etf_instrument(kind="mutual_fund", name=name, ticker=ticker, isin=isin)
    if listed_fmv_for_isin(isin) is not None:
        # The 2018 list holds shares and exchange-traded units; an INF ISIN is never a share.
        return "etf" if etf_like or isin.startswith("INF") else "equity"
    found = conn.execute(
        "SELECT kind FROM price_feed_candidates WHERE upper(isin) = ? ORDER BY trade_date DESC LIMIT 1",
        (isin,),
    ).fetchone()
    if found is not None and str(found["kind"] or "").lower() in (
        "equity",
        "etf",
        "mutual_fund",
    ):
        return str(found["kind"]).lower()
    if isin.startswith("INF"):
        try:
            from casparser_isin import MFISINDb

            with MFISINDb() as isin_db:
                if isin_db.direct_isin_lookup(isin):
                    return "etf" if etf_like else "mutual_fund"
        except Exception:  # the bundled fund list is only a hint
            pass
    return None


def _normalise_file_kinds(
    conn: sqlite3.Connection,
    parsed: ParsedStatement,
    warnings: list[str],
) -> ParsedStatement:
    """A file never changes the kind of an instrument the app already has, with or without rows.

    A new instrument takes the file's kind, except that a share, ETF or fund of the app's own
    lists never becomes a custom asset. Each difference is a short warning; no row is refused.
    """
    changed: dict[str, object] = {}
    kind_warnings: dict[str, str] = {}
    for key, inst in parsed.instruments.items():
        file_kind = kind_for_isin(str(inst.kind or "").strip().lower(), inst.isin)
        existing = _find_existing_instrument(conn, inst)
        chosen = file_kind
        if existing is not None:
            existing_kind = str(existing["kind"] or "").strip().lower() or file_kind
            chosen = kind_for_isin(existing_kind, existing["isin"] or inst.isin)
        elif file_kind == "custom":
            chosen = _known_app_kind(conn, inst) or file_kind
        if chosen != file_kind:
            kind_warnings[key] = (
                f"The file calls {inst.name} {_kind_label(file_kind)}; "
                f"the app keeps it as {_kind_label(chosen)}."
            )
            changed[key] = dataclasses.replace(inst, kind=chosen)
        else:
            changed[key] = inst
    if kind_warnings:
        parsed = dataclasses.replace(parsed, instruments=changed)
        for key in sorted(kind_warnings):
            warnings.append(redact_text(kind_warnings[key]))
    return parsed


def _accounts_with_these_trades(
    conn: sqlite3.Connection,
    parsed: ParsedStatement,
    matching: parser_registry.AccountMatching,
    *,
    chosen: Collection[str],
    confirmations: Mapping[str, str],
) -> tuple[dict[str, int], str | None]:
    """The account that already has a tradebook's trades, when its file name led to another one.

    A tradebook names its account only in the file name, so a renamed copy would become a second
    account with every trade twice. A trade number belongs to one account. Returns the accounts to
    file under, and what to tell the user.
    """
    for acc in parsed.accounts:
        key = acc.account_key
        own_id = matching.existing_acc_ids.get(key)
        if key in chosen or (own_id is not None and acc.external_id != "ZERODHA-PRIMARY"):
            continue
        keys = [
            ev.dedup_key
            for ev in parsed.events
            if ev.account_key == key and str(ev.detail.get("trade_id") or "").strip()
        ]
        holders = conn.execute(
            """
            SELECT a.id, a.kind, a.institution, a.external_id, a.owner_pan
            FROM accounts a
            WHERE a.status = 'active' AND a.id IN (
                SELECT le.account_id FROM ledger_events le
                WHERE le.source_kind = 'zerodha_tradebook' AND le.event_type != 'REVERSAL'
                  AND le.dedup_key IN (SELECT value FROM json_each(?))
                  AND NOT EXISTS (
                      SELECT 1 FROM ledger_events rev
                      WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
                  )
            )
            ORDER BY a.id
            """,
            (json.dumps(keys),),
        ).fetchall()
        if not holders or own_id in {int(h["id"]) for h in holders}:
            continue
        labels = [format_account_label(h["institution"], h["external_id"], h["kind"]) for h in holders]
        owner = holders[0]["owner_pan"]
        if len(holders) == 1 and confirmations.get(key, owner) == owner:
            return {key: int(holders[0]["id"])}, (
                f"The same trades are already in {labels[0]}, so this file goes there."
            )
        return {}, (
            f"Trades in this file are already in {' and '.join(labels)}. Link the file to "
            f"{'one of these accounts' if len(labels) > 1 else 'that account'}, or they will be counted twice."
        )
    return {}, None


def preview_import(
    conn: sqlite3.Connection,
    raw_bytes: bytes,
    filename: str,
    *,
    password: str | None = None,
    source_kind: str | None = None,
    force_reparse: bool = False,
    pan_confirmations: Mapping[str, str] | None = None,
    account_overrides: Mapping[str, int] | None = None,
    mapping: Mapping[str, object] | None = None,
    recipe_id: str | None = None,
    account_pins: Mapping[str, int] | None = None,
    fd_instrument_pins: Mapping[str, int] | None = None,
    instrument_pins: Mapping[str, int] | None = None,
    instrument_answers: Mapping[str, str] | None = None,
    is_reread: bool = False,
) -> ImportPreview:
    """Pure read-only preview: classifies +New, =Duplicate, !Conflict and PAN confirmations."""
    confirmations = clean_confirmations(pan_confirmations)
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
    parsed = detect_and_parse(
        raw_bytes,
        filename,
        password=password,
        source_kind=source_kind,
        mapping=mapping,
        recipe_id=recipe_id,
        conn=conn,
    )
    return preview_statement(
        conn,
        parsed,
        hashlib.sha256(raw_bytes).hexdigest(),
        filename,
        force_reparse=force_reparse,
        pan_confirmations=confirmations,
        account_overrides=account_overrides,
        account_pins=account_pins,
        fd_instrument_pins=fd_instrument_pins,
        instrument_pins=instrument_pins,
        instrument_answers=instrument_answers,
        is_reread=is_reread,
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
    account_overrides: Mapping[str, int] | None = None,
    account_pins: Mapping[str, int] | None = None,
    fd_instrument_pins: Mapping[str, int] | None = None,
    instrument_pins: Mapping[str, int] | None = None,
    instrument_answers: Mapping[str, str] | None = None,
    is_reread: bool = False,
    joint_primary_account_ids: Collection[int] | None = None,
) -> ImportPreview:
    """Preview an already parsed statement. Undo replays stored statements through this.

    `ask_depository=False` skips the trial runs that work out depository questions when the file
    has no depository rows; it never changes the answer for a file that has some.
    """
    confirmations = clean_confirmations(pan_confirmations)
    warnings = list(parsed.warnings)
    last_event_id = int(conn.execute("SELECT COALESCE(MAX(id), 0) FROM ledger_events").fetchone()[0])
    parsed = _normalise_file_kinds(conn, parsed, warnings)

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

    overrides = clean_account_overrides(conn, account_overrides)
    pins = clean_account_overrides(conn, account_pins)
    inst_pins: dict[str, int] = {
        str(k): int(v) for k, v in (instrument_pins or {}).items() if v is not None
    }
    inst_answered_different: set[str] = set()
    _MAX_SQLITE_INT = (1 << 63) - 1
    for raw_k, raw_ans in (instrument_answers or {}).items():
        key = str(raw_k)
        ans = str(raw_ans or "").strip()
        if ans == "different_share":
            inst_answered_different.add(key)
        elif ans.startswith("use_existing:"):
            try:
                target_id = int(ans.split(":", 1)[1])
            except ValueError as exc:
                raise IngestionError(f"Invalid instrument answer '{raw_ans}' for {key}.") from exc
            if target_id < 1 or target_id > _MAX_SQLITE_INT:
                raise IngestionError(f"Invalid instrument id in answer '{raw_ans}' for {key}.")
            inst = parsed.instruments.get(key)
            if inst is None:
                continue
            cand = conn.execute(
                "SELECT id, kind, isin, ticker, currency FROM instruments WHERE id = ?",
                (target_id,),
            ).fetchone()
            if cand is None or str(cand["kind"] or "") == "benchmark":
                raise IngestionError(f"Chosen instrument #{target_id} is not a valid match for {key}.")
            from chavanni.core.ledger.listing import _normalize_ticker

            cand_ccy = str(cand["currency"] or "INR").strip().upper() or "INR"
            inst_ccy = str(inst.currency or "INR").strip().upper() or "INR"
            if cand_ccy != inst_ccy:
                raise IngestionError(
                    f"Chosen instrument #{target_id} is in {cand_ccy}, "
                    f"which does not match {inst.name or key} ({inst_ccy})."
                )

            cand_kind = str(cand["kind"] or "")
            kind_ok = cand_kind == inst.kind or (
                cand_kind in ("equity", "etf") and inst.kind in ("equity", "etf")
            )
            ticker_ok = (
                bool(inst.ticker)
                and bool(cand["ticker"])
                and _normalize_ticker(cand["ticker"]) == _normalize_ticker(inst.ticker)
            )
            isin_ok = bool(inst.isin) and str(cand["isin"] or "").strip().upper() == inst.isin.strip().upper()
            is_etrade_cash_company = (
                parsed.source_kind == "etrade_cash_transactions"
                and not inst.isin
                and not inst.ticker
                and inst_ccy != "INR"
            )
            is_ticker_to_tickerless_usd = (
                inst_ccy != "INR"
                and not inst.isin
                and bool(inst.ticker)
                and not str(cand["isin"] or "").strip()
                and not str(cand["ticker"] or "").strip()
            )
            if not kind_ok or not (
                ticker_ok
                or isin_ok
                or is_etrade_cash_company
                or is_ticker_to_tickerless_usd
            ):
                raise IngestionError(
                    f"Chosen instrument #{target_id} does not match {inst.name or key}."
                )
            inst_pins[key] = target_id
        else:
            raise IngestionError(f"Unsupported instrument answer '{raw_ans}' for {key}.")
    acc_by_key = {a.account_key: a for a in parsed.accounts}

    # Refuse currency mismatches early in preview (covers mixed parsers, mapped files targeting
    # a foreign holding, re-reads of old CSVs whose `currency` column was previously ignored, and
    # files whose ISIN already has live rows in another currency).
    from chavanni.core.ingest.pipeline.common import check_or_release_isin_currency_conflict
    from chavanni.core.ledger.models import normalize_currency, validate_instrument_currency_rules

    seen_isins_ccy: dict[str, tuple[str, str]] = {}
    for ikey, inst in parsed.instruments.items():
        try:
            inst_ccy = validate_instrument_currency_rules(
                currency=inst.currency,
                kind=inst.kind,
                isin=inst.isin,
                amfi_code=inst.amfi_code,
            )
        except ValueError as exc:
            raise IngestionError(str(exc)) from exc
        if inst.isin:
            clean_isin = inst.isin.strip().upper()
            prev = seen_isins_ccy.get(clean_isin)
            if prev is not None and prev[0] != inst_ccy:
                raise IngestionError(
                    f"{inst.name} ({clean_isin}) mixes {prev[0]} and {inst_ccy} in the same file. "
                    "Keep one currency per share."
                )
            seen_isins_ccy[clean_isin] = (inst_ccy, inst.name)
        pinned_id = inst_pins.get(ikey)
        if pinned_id is not None:
            pinned_row = conn.execute(
                "SELECT id, name, currency FROM instruments WHERE id = ?",
                (int(pinned_id),),
            ).fetchone()
            if pinned_row is not None:
                pinned_ccy = normalize_currency(pinned_row["currency"])
                if pinned_ccy != inst_ccy:
                    raise IngestionError(
                        f"{inst.name} was previously saved in {pinned_ccy}, but reading this file "
                        f"now gives {inst_ccy}. Undo the original import first, then import the "
                        f"file again in {inst_ccy}."
                    )
        elif inst.isin:
            check_or_release_isin_currency_conflict(conn, inst.isin, inst_ccy, release=False)
    for ev in parsed.events:
        inst = parsed.instruments.get(ev.instrument_key)
        if inst is not None:
            ev_ccy = normalize_currency(ev.currency)
            inst_ccy = normalize_currency(inst.currency)
            if ev_ccy != inst_ccy:
                raise IngestionError(
                    f"{inst.name} is recorded in {inst_ccy}, but this file does not supply "
                    f"{inst_ccy} amounts. Use Chavanni CSV or statement-v1 with currency={inst_ccy}."
                )

    def _match_accounts() -> parser_registry.AccountMatching:
        return parser_registry.match_accounts(
            conn,
            parsed,
            confirmations,
            overrides,
            account_pins=pins,
            joint_primary_account_ids=joint_primary_account_ids,
        )

    matching = _match_accounts()
    info_notes: list[str] = list(parsed.info_notes)
    if parsed.source_kind == "etrade_cash_transactions" and not is_reread:
        from chavanni.core.ingest.pipeline.common import find_prior_cash_company_pin

        cash_pan: str | None = None
        for pan_val in matching.effective_pan_by_key.values():
            if pan_val:
                cash_pan = pan_val
                break
        if cash_pan is None:
            cash_pan = matching.assumed_pan
        for ikey, inst in parsed.instruments.items():
            if ikey in inst_pins or ikey in inst_answered_different or inst.different_share:
                continue
            comp_key = str((inst.metadata or {}).get("etrade_company_name") or "").strip()
            if not comp_key:
                continue
            prior_id = find_prior_cash_company_pin(conn, company_key=comp_key, owner_pan=cash_pan)
            if prior_id is not None:
                inst_pins[ikey] = prior_id
    elif not is_reread:
        from chavanni.core.ingest.pipeline.common import find_prior_usd_ticker_isin_pin

        non_inr_pan = (
            next((p for p in matching.effective_pan_by_key.values() if p), None)
            or matching.assumed_pan
        )
        for ikey, inst in parsed.instruments.items():
            if (
                ikey in inst_pins
                or ikey in inst_answered_different
                or inst.different_share
                or inst.isin
                or not inst.ticker
                or normalize_currency(inst.currency) == "INR"
                or inst.kind not in ("equity", "etf")
            ):
                continue
            # Check this owner's remembered ISIN link BEFORE falling back to any ISIN-less row
            # (which could belong to another household member with the same employer ticker).
            prior_id = find_prior_usd_ticker_isin_pin(
                conn, ticker=inst.ticker, currency=inst.currency, owner_pan=non_inr_pan
            )
            if prior_id is not None:
                inst_pins[ikey] = prior_id
    if parsed.source_kind == "zerodha_tradebook":
        found_pins, account_note = _accounts_with_these_trades(
            conn, parsed, matching, chosen={*overrides, *pins}, confirmations=confirmations
        )
        if found_pins:
            pins = {**pins, **found_pins}
            matching = _match_accounts()
        if account_note:
            warnings.append(account_note)
            if found_pins:
                info_notes.append(account_note)
    assumed_pan = matching.assumed_pan
    unconfirmed = matching.unconfirmed
    existing_acc_ids = matching.existing_acc_ids
    account_identities = matching.account_identities
    effective_pan_by_key = matching.effective_pan_by_key
    account_pans = matching.account_pans
    secondary_joint_keys = matching.secondary_joint_keys
    warnings.extend(redact_text(w) for w in matching.account_warnings)
    warnings.extend(redact_text(w) for w in matching.holder_warnings)
    if parsed.events:
        # Keep each row's place in its own file for a stable same-day order (issue #138). A parser
        # that already saved the place it read (a tradebook sorted before returning) keeps it.
        # The detail dict is per-row and mutable; avoid rebuilding every ParsedEvent.
        for idx, ev in enumerate(parsed.events):
            if "_row_index" not in ev.detail:
                ev.detail["_row_index"] = idx
    if fd_instrument_pins:
        pinned_instruments = dict(parsed.instruments)
        changed = False
        for inst_key, inst in parsed.instruments.items():
            if (
                inst.fd_account_key is not None
                and inst.fd_instrument_id is None
                and inst_key in fd_instrument_pins
            ):
                pinned_instruments[inst_key] = dataclasses.replace(
                    inst, fd_instrument_id=int(fd_instrument_pins[inst_key])
                )
                changed = True
        if changed:
            parsed = dataclasses.replace(parsed, instruments=pinned_instruments)
    fd_matches: dict[str, int | None] = {}
    fd_bases: dict[str, str] = {}
    pending_fd_bases: dict[tuple[object, ...], str] = {}
    new_fd_instruments: dict[str, ParsedInstrument] = {}
    for inst in parsed.instruments.values():
        account_key = inst.fd_account_key
        if account_key is None:
            continue
        account_id = existing_acc_ids.get(account_key)
        found = _find_existing_instrument(conn, inst, account_id)
        fd_matches[inst.instrument_key] = int(found["id"]) if found is not None else None
        if found is not None:
            basis = deposit_terms(found["metadata"]).get("dedup_basis") or deposit_dedup_key(found["name"], "")
            if inst.fd_instrument_id is not None:
                new_fd_instruments[inst.instrument_key] = dataclasses.replace(
                    inst, metadata=json.loads(found["metadata"]),
                )
        else:
            terms = deposit_terms(inst.metadata)
            scope = account_id or (account_identities.get(account_key), effective_pan_by_key.get(account_key))
            key = (scope, *deposit_identity(inst.name, terms.get("reference", "")))
            if key not in pending_fd_bases:
                pending_fd_bases[key] = new_deposit_basis()
            basis = pending_fd_bases[key]
            new_fd_instruments[inst.instrument_key] = dataclasses.replace(
                inst, metadata={"fixed_deposit": {**terms, "dedup_basis": basis}},
            )
        fd_bases[inst.instrument_key] = basis
    if fd_bases:
        parsed = dataclasses.replace(
            parsed,
            instruments={**parsed.instruments, **new_fd_instruments},
            events=[
                dataclasses.replace(ev, dedup_key=compute_dedup_key(
                    event_type=ev.event_type,
                    instrument_key=fd_event_basis(fd_bases[ev.instrument_key], ev.detail),
                    trade_date=ev.trade_date, quantity=ev.quantity, amount=ev.amount,
                )) if ev.instrument_key in fd_bases else ev
                for ev in parsed.events
            ],
        )
    if parsed.source_kind in (
        CHAVANNI_CSV_SOURCE,
        STATEMENT_V1_SOURCE,
        MAPPED_SOURCE,
        *SCHWAB_SOURCE_KINDS,
    ):
        parsed = dataclasses.replace(
            parsed,
            events=number_repeated_rows(parsed.events, {**account_identities, **existing_acc_ids}),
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
    stored_keys: dict[int, set[str]] = {}
    dedup_cache: dict[tuple[int, str], list[sqlite3.Row]] = {}
    suppressed_cache: dict[tuple[int, str], int] = {}

    def _is_stored_key(acc_id: int, dedup_key: str) -> bool:
        if acc_id not in stored_keys:
            stored_keys[acc_id] = _stored_dedup_keys(conn, acc_id)
        return dedup_key in stored_keys[acc_id]

    def _rows_with_key(acc_id: int, dedup_key: str) -> list[sqlite3.Row]:
        """The account's active rows with this dedup key, from every source kind."""
        if not _is_stored_key(acc_id, dedup_key):
            return []
        key = (acc_id, dedup_key)
        if key not in dedup_cache:
            dedup_cache[key] = _active_events_for_dedup_all_sources(conn, acc_id, dedup_key)
        return dedup_cache[key]

    def _suppressed_with_key(acc_id: int, dedup_key: str) -> int:
        """How many rows of this source and dedup key are to stay out."""
        if not _is_stored_key(acc_id, dedup_key):
            return 0
        key = (acc_id, dedup_key)
        if key not in suppressed_cache:
            suppressed_cache[key] = _suppressed_count_for_dedup(
                conn, parsed.source_kind, acc_id, dedup_key
            )
        return suppressed_cache[key]

    ignored_list = list_ignored_instruments(conn)
    ignored_ev_counts: dict[str, int] = {}
    ignored_inst_keys: set[str] = set()
    link_groups = link_resolution(conn)
    group_cache: dict[int, tuple[int, ...]] = {}

    def _group_for(iid: int) -> tuple[int, ...]:
        if iid not in group_cache:
            group_cache[iid] = link_groups.group_of(iid)
        return group_cache[iid]

    inst_row_cache: dict[tuple[object, ...], sqlite3.Row | None] = {}

    def _cached_inst_row(inst: ParsedInstrument) -> sqlite3.Row | None:
        pinned = inst_pins.get(inst.instrument_key)
        if pinned is not None:
            key = ("pin", pinned)
            if key not in inst_row_cache:
                inst_row_cache[key] = _find_existing_instrument(conn, inst, pinned_id=pinned)
            return inst_row_cache[key]
        if inst.fd_account_key is not None:
            key = (inst.instrument_key,)
            if key not in inst_row_cache:
                inst_row_cache[key] = _find_existing_instrument(
                    conn, inst, existing_acc_ids.get(inst.fd_account_key),
                )
            return inst_row_cache[key]
        key = (
            getattr(inst, "isin", None),
            getattr(inst, "amfi_code", None),
            getattr(inst, "ticker", None),
            getattr(inst, "kind", None),
            getattr(inst, "name", None),
        )
        if key not in inst_row_cache:
            inst_row_cache[key] = _find_existing_instrument(conn, inst)
        return inst_row_cache[key]

    def _row_kind(inst: ParsedInstrument) -> str:
        row = _cached_inst_row(inst)
        return str(row["kind"]) if row is not None else inst.kind

    event_partners = parsed_event_partners(parsed.events)
    same_day_conflict_cache: dict[tuple[object, ...], list[sqlite3.Row]] = {}
    cross_source_conflict_cache: dict[tuple[object, ...], list[sqlite3.Row]] = {}
    used_conflict_ids: set[int] = set()
    linked_duplicate_rows: dict[int, int] = {}
    removed_copy_rows: set[int] = set()
    linked_group_rows_cache: dict[tuple[int, tuple[int, ...]], list[sqlite3.Row]] = {}

    def _same_trade_row(ev: object, row: sqlite3.Row) -> bool:
        if str(row["event_type"]) != str(ev.event_type):  # type: ignore[attr-defined]
            return False
        if str(row["trade_date"]) != ev.trade_date.isoformat():  # type: ignore[attr-defined]
            return False
        if Decimal(str(row["quantity"])) != Decimal(str(ev.quantity)):  # type: ignore[attr-defined]
            return False
        if Decimal(str(row["amount"])) != Decimal(str(ev.amount)):  # type: ignore[attr-defined]
            return False
        ev_detail = getattr(ev, "detail", None) or {}
        try:
            row_detail = json.loads(str(row["detail"] or "{}"))
        except (TypeError, ValueError):
            row_detail = {}
        if ev_detail.get("fd_summary_terms") != (row_detail or {}).get("fd_summary_terms"):
            return False
        ev_tid = str(ev_detail.get("trade_id") or "").strip().upper()
        row_tid = str((row_detail or {}).get("trade_id") or "").strip().upper()
        if ev_tid and row_tid and ev_tid != row_tid:
            return False
        return True

    def _linked_isin_duplicate_row(
        ev: object,
        acc_id: int | None,
        inst_group: tuple[int, ...] | None,
        current_inst_id: int | None,
    ) -> sqlite3.Row | None:
        """A Zerodha trade re-issued under the linked new ISIN is the same row, not a conflict."""
        if parsed.source_kind != "zerodha_tradebook" or acc_id is None:
            return None
        if not inst_group or len(inst_group) <= 1:
            return None
        cache_key = (int(acc_id), tuple(int(i) for i in inst_group))
        if cache_key not in linked_group_rows_cache:
            marks = ",".join("?" for _ in inst_group)
            linked_group_rows_cache[cache_key] = conn.execute(
                f"""
                SELECT le.id, le.instrument_id, le.event_type, le.trade_date, le.quantity,
                       le.amount, le.detail, le.occurrence_index
                FROM ledger_events le
                WHERE le.account_id = ? AND le.source_kind = ? AND le.instrument_id IN ({marks})
                  AND le.event_type != 'REVERSAL'
                  AND NOT EXISTS (
                      SELECT 1 FROM ledger_events rev
                      WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
                  )
                ORDER BY le.id
                """,
                (int(acc_id), parsed.source_kind, *inst_group),
            ).fetchall()
        for row in linked_group_rows_cache[cache_key]:
            if int(row["id"]) in used_conflict_ids:
                continue
            if current_inst_id is not None and int(row["instrument_id"]) == current_inst_id:
                continue
            if _same_trade_row(ev, row):
                return row
        return None

    same_sources = dedup_sources(parsed.source_kind)
    # Ordinary duplicates (including a row of the same file under the old ISIN) are matched
    # before a linked-ISIN duplicate, so one held row is claimed by at most one file row.
    for ev in parsed.events:
        if ev.account_key in secondary_joint_keys:
            continue
        acc_id = existing_acc_ids.get(ev.account_key)
        if acc_id is None:
            continue
        active_matches = [
            r
            for r in _rows_with_key(acc_id, ev.dedup_key)
            if r["source_kind"] in same_sources
        ]
        if ev.occurrence_index < len(active_matches):
            used_conflict_ids.add(int(active_matches[ev.occurrence_index]["id"]))

    ignored_fd_ids = {
        int(it["instrument_id"])
        for it in ignored_list
        if str(it.get("kind") or "").lower() == FIXED_DEPOSIT_KIND
    }

    def _ignored_match(
        inst: ParsedInstrument, inst_row: sqlite3.Row | None, acc_id: int | None
    ) -> dict[str, object] | None:
        if not ignored_list:
            return None
        existing_id = int(inst_row["id"]) if inst_row is not None else None
        if existing_id is None and inst.kind == FIXED_DEPOSIT_KIND and acc_id is not None and ignored_fd_ids:
            existing_id = find_ignored_deposit_id(
                conn,
                acc_id,
                inst.name,
                deposit_terms(inst.metadata).get("reference", ""),
                ignored_fd_ids,
            )
        return match_ignored_instrument(
            ignored_list,
            existing_instrument_id=existing_id,
            isin=inst.isin,
            amfi_code=inst.amfi_code,
            ticker=inst.ticker,
            kind=inst.kind,
        )

    # Old rows that this file already confirms as duplicates are used up before any question
    # is picked. The pass runs over the whole file first because a duplicate may come after
    # the rows that clash with it.
    cover_rows_cache: dict[int, list[sqlite3.Row]] = {}
    clash_rows: dict[int, tuple[list[sqlite3.Row], list[sqlite3.Row]]] = {}
    for row_idx, ev in enumerate(parsed.events):
        acc = acc_by_key[ev.account_key]
        inst = parsed.instruments[ev.instrument_key]
        if ev.account_key in secondary_joint_keys:
            continue
        acc_id = existing_acc_ids.get(ev.account_key)
        eff_pan = effective_pan_by_key.get(ev.account_key)
        inst_row = _cached_inst_row(inst)
        inst_group = _group_for(int(inst_row["id"])) if inst_row is not None else None
        if _ignored_match(inst, inst_row, acc_id) is not None:
            continue
        if acc_id is not None:
            all_matches = _rows_with_key(acc_id, ev.dedup_key)
            active_matches = [
                r for r in all_matches if r["source_kind"] in same_sources
            ]
            if ev.occurrence_index < len(active_matches):
                used_conflict_ids.add(int(active_matches[ev.occurrence_index]["id"]))
                continue
            if ev.occurrence_index < len(active_matches) + _suppressed_with_key(
                acc_id, ev.dedup_key
            ):
                continue
            matched_other = _same_dedup_conflict_from_other_source(
                parsed.source_kind, ev, all_matches
            )
            if matched_other is not None and not ev.detail.get(
                "cdsl_depository_txn"
            ) and not (
                ev.detail.get("opening_balance_only")
                or ev.detail.get("demat_opening_balance")
            ):
                used_conflict_ids.add(int(matched_other["id"]))
                continue
        is_opening_only = bool(
            ev.detail.get("opening_balance_only") or ev.detail.get("demat_opening_balance")
        )
        if eff_pan and inst_row is not None and not is_opening_only:
            cover_rows = _covering_folio_duplicates(
                conn,
                eff_pan,
                int(inst_row["id"]),
                acc,
                ev,
                existing_acc_ids.get(ev.account_key),
                group_ids=inst_group,
            )
            cover_rows_cache[row_idx] = cover_rows
            if cover_rows:
                used_conflict_ids.add(int(cover_rows[0]["id"]))
                continue
        if ev.detail.get("cdsl_depository_txn") and inst_row is not None and acc_id is not None:
            copy = next(
                (
                    (int(row["id"]), removed)
                    for row, removed in _depository_copies(conn, acc_id, ev, inst_group or ())
                    if int(row["id"]) not in used_conflict_ids
                ),
                None,
            )
            if copy is not None:
                used_conflict_ids.add(copy[0])
                if copy[1]:
                    removed_copy_rows.add(row_idx)
                else:
                    linked_duplicate_rows[row_idx] = copy[0]
        # Depository rows are settled against broker trades by the settlement rule, not matched
        # row by row here (issue #14).
        if inst_row is None or is_opening_only or ev.detail.get("cdsl_depository_txn"):
            continue
        linked_dup = _linked_isin_duplicate_row(
            ev, acc_id, inst_group, int(inst_row["id"])
        )
        if linked_dup is not None:
            linked_duplicate_rows[row_idx] = int(linked_dup["id"])
            used_conflict_ids.add(int(linked_dup["id"]))
            continue
        if acc_id is not None:
            same_key = (
                acc_id,
                int(inst_row["id"]),
                tuple(inst_group) if inst_group is not None else (),
                ev.trade_date,
                ev.event_type,
                ev.dedup_key,
                str((ev.detail or {}).get("trade_id") or "").strip(),
            )
            own_rows = same_day_conflict_cache.get(same_key)
            if own_rows is None:
                own_rows = _same_day_conflicts(
                    conn, acc_id, int(inst_row["id"]), ev, group_ids=inst_group
                )
                same_day_conflict_cache[same_key] = own_rows
        else:
            own_rows = []
        if inst.kind == FIXED_DEPOSIT_KIND:
            # A prior manual row can have a different dedup key; exact movements still count once.
            exact = next((
                row for row in own_rows
                if int(row["id"]) not in used_conflict_ids and _same_trade_row(ev, row)
            ), None)
            if exact is not None:
                linked_duplicate_rows[row_idx] = int(exact["id"])
                used_conflict_ids.add(int(exact["id"]))
                continue
        if eff_pan:
            cross_key = (
                eff_pan,
                int(inst_row["id"]),
                tuple(inst_group) if inst_group is not None else (),
                acc_id,
                ev.trade_date,
                ev.event_type,
                abs(ev.quantity),
                abs(ev.amount),
            )
            other_rows = cross_source_conflict_cache.get(cross_key)
            if other_rows is None:
                other_rows = _cross_source_conflicts(
                    conn, eff_pan, int(inst_row["id"]), acc_id, ev, group_ids=inst_group
                )
                cross_source_conflict_cache[cross_key] = other_rows
        else:
            other_rows = []
        if own_rows or other_rows:
            clash_rows[row_idx] = (own_rows, other_rows)

    # One stored row explains at most one row of this file, and one file row uses at most one
    # stored row. Include the skip records this same file already has, but never another file's.
    picked: dict[int, tuple[sqlite3.Row, bool]] = {}
    reserved_ids = set(used_conflict_ids)
    if existing_file is not None and clash_rows:
        existing_id = int(existing_file["id"])
        remembered = conn.execute(
            """
            SELECT sc.incoming_fingerprint, sc.ledger_fingerprint
            FROM skipped_conflicts sc
            JOIN import_files f ON f.id = sc.import_file_id AND f.status = 'committed'
            WHERE sc.import_file_id = ?
            ORDER BY sc.id
            """,
            (existing_id,),
        ).fetchall()
        if remembered:
            fp_by_row: dict[str, list[int]] = defaultdict(list)
            for row_idx in clash_rows:
                ev = parsed.events[row_idx]
                fp_by_row[
                    incoming_fingerprint(ev, partners=event_partners.get(id(ev), ()))
                ].append(row_idx)
            ledger_fps: dict[int, str | None] = {}
            fixed_stored: set[int] = set()
            for mem in remembered:
                for row_idx in fp_by_row.get(str(mem["incoming_fingerprint"]), ()):
                    if row_idx in picked:
                        continue
                    own_rows, other_rows = clash_rows[row_idx]
                    for own_flag, rows in ((True, own_rows), (False, other_rows)):
                        for row in rows:
                            sid = int(row["id"])
                            if sid in reserved_ids or sid in fixed_stored:
                                continue
                            if sid not in ledger_fps:
                                found = active_ledger_fingerprint(conn, sid)
                                ledger_fps[sid] = found[0] if found is not None else None
                            if ledger_fps[sid] == str(mem["ledger_fingerprint"]):
                                picked[row_idx] = (row, own_flag)
                                fixed_stored.add(sid)
                                reserved_ids.add(sid)
                                break
                        if row_idx in picked:
                            break
    entries = [
        (row_idx, parsed.events[row_idx], own_rows, other_rows)
        for row_idx, (own_rows, other_rows) in clash_rows.items()
        if row_idx not in picked
    ]
    if entries:
        for row_idx, chosen in _best_conflict_assignment(entries, reserved_ids).items():
            picked[row_idx] = chosen

    for row_idx, ev in enumerate(parsed.events):
        acc = acc_by_key[ev.account_key]
        inst = parsed.instruments[ev.instrument_key]
        target = account_identities.get(ev.account_key)
        if target and target != (acc.kind, acc.institution, acc.external_id):
            acc_label = format_account_label(target[1], target[2], target[0])
        else:
            acc_label = format_account_label(acc.institution, acc.external_id, acc.kind)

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
                    instrument_kind=_row_kind(inst),
                )
            )
            continue

        acc_id = existing_acc_ids.get(ev.account_key)
        eff_pan = effective_pan_by_key.get(ev.account_key)
        status = "new"
        reason = "New transaction"
        conflicting_id: int | None = None
        held_id: int | None = None
        skipped_before_flag = False
        inst_row = _cached_inst_row(inst)
        inst_group = _group_for(int(inst_row["id"])) if inst_row is not None else None

        ignored_hit = _ignored_match(inst, inst_row, acc_id)
        if ignored_hit is not None:
            ignored_inst_keys.add(ev.instrument_key)
            ignored_ev_counts[inst.name] = ignored_ev_counts.get(inst.name, 0) + 1
            diff_events.append(
                DiffEvent(
                    status="duplicate",
                    reason="Ignored instrument (manage in Settings → Sync & Backups)",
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
                    instrument_kind=_row_kind(inst),
                )
            )
            continue

        covering_duplicate = False
        clashing: list[int] = []
        if acc_id is not None:
            all_matches = _rows_with_key(acc_id, ev.dedup_key)
            active_matches = [
                r for r in all_matches if r["source_kind"] in same_sources
            ]
            if ev.occurrence_index < len(active_matches):
                status = "duplicate"
                held_id = int(active_matches[ev.occurrence_index]["id"])
                reason = f"Matches existing ledger event #{held_id}."
                reason = _epf_duplicate_reason(conn, ev, held_id, reason)
            else:
                if ev.occurrence_index < len(active_matches) + _suppressed_with_key(
                    acc_id, ev.dedup_key
                ):
                    status = "duplicate"
                    reason = (
                        "Previously deleted or edited by user"
                        if ev.occurrence_index
                        < len(active_matches)
                        + _user_suppressed_count_for_dedup(
                            conn, parsed.source_kind, acc_id, ev.dedup_key
                        )
                        else "Reversed later, as another imported statement shows"
                    )
                else:
                    matched_other = _same_dedup_conflict_from_other_source(
                        parsed.source_kind, ev, all_matches
                    )
                    if matched_other is not None and not ev.detail.get(
                        "cdsl_depository_txn"
                    ) and not (
                        ev.detail.get("opening_balance_only")
                        or ev.detail.get("demat_opening_balance")
                    ):
                        status = "conflict"
                        conflicting_id = int(matched_other["id"])
                        clashing = [conflicting_id]
                        other_file = redact_text(
                            str(matched_other["filename"] or matched_other["source_kind"])
                        )
                        reason = (
                            f"Same trade is already in {other_file} "
                            f"(#{conflicting_id})."
                        )

        is_opening_only = bool(
            ev.detail.get("opening_balance_only") or ev.detail.get("demat_opening_balance")
        )
        if (
            status == "new"
            and eff_pan
            and inst_row is not None
            and not is_opening_only
        ):
            cover_rows = cover_rows_cache.get(row_idx)
            if cover_rows is None:
                cover_rows = _covering_folio_duplicates(
                    conn,
                    eff_pan,
                    int(inst_row["id"]),
                    acc,
                    ev,
                    existing_acc_ids.get(ev.account_key),
                    group_ids=inst_group,
                )
            if cover_rows:
                crow = cover_rows[0]
                status = "duplicate"
                held_id = int(crow["id"])
                covering_duplicate = True
                reason = redact_text(
                    f"Same transaction in covering folio {crow['institution']} · "
                    f"{crow['external_id']} (#{crow['id']})"
                )
        if status == "new" and row_idx in linked_duplicate_rows:
            held_id = linked_duplicate_rows[row_idx]
            status = "duplicate"
            reason = f"Matches existing ledger event #{held_id}."
        if status == "new" and row_idx in removed_copy_rows:
            status = "duplicate"
            covering_duplicate = True  # nothing held to check again at commit
            reason = "Previously deleted or edited by user"
        if status == "new" and row_idx in picked:
            named, from_own_account = picked[row_idx]
            own_rows, other_rows = clash_rows[row_idx]
            status = "conflict"
            conflicting_id = int(named["id"])
            clashing = list(
                dict.fromkeys(
                    [conflicting_id, *(int(row["id"]) for row in [*own_rows, *other_rows])]
                )
            )
            if from_own_account and inst.kind == FIXED_DEPOSIT_KIND:
                reason = f"Same-day {ev.event_type} exists for this deposit (#{named['id']}: {format_inr(Decimal(str(named['amount'])), 2)})."
            else:
                # A balance's quantity can be the rupee amount, which privacy mode only masks
                # when it is written as money.
                saved = _saved_amount(named)
                if _row_kind(inst) not in CASH_LEDGER_KINDS:
                    saved = f"{format_units(Decimal(str(named['quantity'])))} units, {saved}"
                if from_own_account:
                    reason = f"Same-day {ev.event_type} exists (#{named['id']}: {saved})"
                else:
                    other_lbl = redact_text(format_account_label(named["institution"], named["external_id"]))
                    reason = (
                        f"Cross-source match in {other_lbl} "
                        f"(#{named['id']} on {named['trade_date']}: {saved})"
                    )

        if status == "conflict" and clashing:
            decision_pan = account_pans.get(ev.account_key) or ""
            decision_identity = account_identities[ev.account_key]
            checked_ids = (
                [int(conflicting_id)] if conflicting_id is not None else clashing
            )
            if _conflict_was_skipped(
                conn,
                pan=decision_pan,
                account_identity=decision_identity,
                incoming_fp=incoming_fingerprint(ev, partners=event_partners.get(id(ev), ())),
                clashing_ids=checked_ids,
            ):
                skipped_before_flag = True
                reason = (
                    f"Skipped before: same as existing ledger event #{conflicting_id}; "
                    "choose again to keep both or replace it."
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
                linked_duplicate=row_idx in linked_duplicate_rows,
                held_event_id=held_id,
                skipped_before=skipped_before_flag,
                instrument_kind=_row_kind(inst),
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
            f"{', '.join(names)} (manage in Settings → Sync & Backups)."
        )

    # Cross-file RSU integrity checks for new/conflict rows against active ledger entries:
    # refuse combining withheld shares with linked cover sales, cover sales dated before their
    # vest, or reusing the same vest key on a different date for the same owner & instrument group.
    # Marked before the trial import, which leaves problem rows out of the holding changes.
    # For E*TRADE files, also run during re-read so per-row problem marks stay consistent across
    # re-read and undo replay.
    run_rsu_cross_file = (not already_imported and not is_reread) or (
        is_reread and parsed.source_kind in ("etrade_gl", "etrade_benefit_history")
    )
    if run_rsu_cross_file:
        from chavanni.core.rsu import (
            rsu_linked_vest_key,
            rsu_vest_key,
            validate_rsu_cross_file_event,
        )

        parsed_acc_by_key = {a.account_key: a for a in parsed.accounts}
        for idx, diff in enumerate(diff_events):
            if diff.status not in ("new", "conflict"):
                continue
            ev = diff.event
            if ev.event_type == "SELL":
                if not rsu_linked_vest_key(ev.detail):
                    continue
            elif ev.event_type == "RSU_VEST":
                if not rsu_vest_key(ev.detail):
                    continue
            else:
                continue
            inst_obj = parsed.instruments.get(ev.instrument_key)
            if inst_obj is None:
                continue
            inst_row_chk = _find_existing_instrument(
                conn,
                inst_obj,
                pinned_id=inst_pins.get(ev.instrument_key),
            )
            if inst_row_chk is None:
                continue
            inst_id_chk = int(inst_row_chk["id"])
            acc_obj = parsed_acc_by_key.get(ev.account_key)
            eff_pan_chk = (
                effective_pan_by_key.get(ev.account_key)
                or (acc_obj.holder_pans[0] if acc_obj and acc_obj.holder_pans else None)
                or assumed_pan
            )
            try:
                validate_rsu_cross_file_event(
                    conn,
                    instrument_id=inst_id_chk,
                    owner_pan=eff_pan_chk,
                    event_type=ev.event_type,
                    trade_date=ev.trade_date,
                    detail=ev.detail,
                )
            except ValueError as exc:
                # For E*TRADE G&L and BenefitHistory, mark a clashing cover/vest row as a per-row
                # problem instead of aborting unrelated rows in the same workbook.
                if (parsed.source_kind == "etrade_gl" and ev.event_type == "SELL") or (
                    parsed.source_kind == "etrade_benefit_history" and ev.event_type == "RSU_VEST"
                ):
                    msg = redact_text(str(exc))
                    diff_events[idx] = dataclasses.replace(
                        diff,
                        status="problem",
                        reason=msg,
                    )
                    label = "cover sale" if ev.event_type == "SELL" else "RSU vest"
                    warnings.append(
                        f"Skipped {label} on {ev.trade_date.isoformat()} for "
                        f"{inst_obj.name}: {msg}"
                    )
                    continue
                raise IngestionError(str(exc)) from exc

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
        info_notes=info_notes,
        incoming_rows=incoming_rows,
        effective_pan_by_key=effective_pan_by_key,
        assumed_pan=assumed_pan,
        force_reparse=force_reparse,
        ask_depository=ask_depository,
        account_overrides=overrides,
        confirmations=confirmations,
        account_pins=pins,
    )

    cancelled = [e for e in parsed.cancelled if e.account_key not in secondary_joint_keys]
    cancelled_rows = (
        rows_cancelled_by_statement(
            conn, parsed.source_kind, parsed.events, cancelled, existing_acc_ids
        )
        if not already_imported
        else []
    )
    if cancelled_rows:
        warnings.append(cancelled_rows_text(conn, cancelled_rows))
    if edited_rows := edited_rows_cancelled_by_statement(
        conn, parsed.source_kind, cancelled, existing_acc_ids
    ):
        warnings.append(edited_cancelled_rows_text(conn, edited_rows))

    # Rows repeat the same reasons, names and labels: each text is redacted once.
    redacted: dict[str, str] = {}

    def _redacted(text: str) -> str:
        if text not in redacted:
            redacted[text] = redact_text(text)
        return redacted[text]

    safe_diff_events: list[DiffEvent] = []
    has_foreign_diff = any(
        normalize_currency(d.event.currency) != "INR" for d in diff_events
    )
    fx_store = None
    has_synced_fx = False
    latest_fx_date: date | None = None
    if has_foreign_diff:
        from chavanni.core.fx import load_fx_store

        fx_store = load_fx_store(conn)
        has_synced_fx = (
            conn.execute(
                "SELECT 1 FROM fx_rates WHERE source = 'sbi_tt_buy' LIMIT 1"
            ).fetchone()
            is not None
        )
        latest_fx_date = fx_store.latest_date("USD")
    for d in diff_events:
        safe = (_redacted(d.reason), _redacted(d.instrument_name), _redacted(d.account_label))
        ev_ccy = normalize_currency(d.event.currency)
        fx_fields: dict[str, object] = {"currency": ev_ccy}
        if ev_ccy != "INR" and fx_store is not None:
            from chavanni.core.ledger.engine import ACQUISITION_EVENTS, acquisition_facts
            from chavanni.core.rounding import to_paisa

            ev = d.event
            ev_detail = ev.detail if isinstance(ev.detail, dict) else {}
            lookup_date: date | None = ev.trade_date
            if ev.event_type in ACQUISITION_EVENTS:
                base_facts = acquisition_facts(ev.event_type, ev_detail, ev.amount)
                if not base_facts.acquired_known:
                    lookup_date = None
                else:
                    raw_acq = ev_detail.get("acquired_on") or ev_detail.get("original_acq_date")
                    if raw_acq:
                        try:
                            lookup_date = date.fromisoformat(str(raw_acq))
                        except ValueError:
                            lookup_date = ev.trade_date
            if lookup_date is not None:
                hit = fx_store.lookup(ev_ccy, lookup_date)
                if hit is not None:
                    fx_fields.update(
                        fx_rate=hit.rate,
                        fx_date=hit.as_of,
                        fx_source=hit.source_label,
                        inr_amount=to_paisa(d.amount * hit.rate),
                    )
                else:
                    fx_fields.update(
                        fx_missing_date=lookup_date,
                        fx_not_fetched=(
                            not has_synced_fx
                            and (latest_fx_date is None or lookup_date > latest_fx_date)
                        ),
                    )
        if safe != (d.reason, d.instrument_name, d.account_label) or ev_ccy != "INR":
            d = dataclasses.replace(
                d,
                reason=safe[0],
                instrument_name=safe[1],
                account_label=safe[2],
                **fx_fields,
            )
        safe_diff_events.append(d)
    safe_groups = [
        dataclasses.replace(
            g,
            instrument_name=redact_text(g.instrument_name),
            reason=redact_text(g.reason),
        )
        for g in depository_groups
    ]
    safe_settled = [
        dataclasses.replace(
            st,
            reason=redact_text(st.reason),
            account_label=redact_text(st.account_label),
        )
        for st in settled_depository
    ]
    from chavanni.core.ingest.models import InstrumentMatchCandidate, InstrumentMatchQuestion
    from chavanni.core.ingest.pipeline.common import (
        company_tokens_match_candidate,
        find_tickerless_usd_company_matches,
        usd_equity_candidates_for_owner,
    )
    from chavanni.core.ledger.isin_history import stored_instrument_row_by_isin
    from chavanni.core.ledger.listing import indian_ticker_matches
    from chavanni.core.tax.fund_class import (
        indian_listed_answer,
        is_foreign_isin,
        is_indian_share_or_etf_isin,
    )

    instrument_questions: list[InstrumentMatchQuestion] = []
    foreign_isin_names: set[str] = set()
    if not already_imported and not is_reread:
        internal_pins = {str(k) for k in (instrument_pins or {})}
        row_counts_by_inst: dict[str, int] = defaultdict(int)
        owner_pan_by_inst: dict[str, str | None] = {}
        for d in safe_diff_events:
            row_counts_by_inst[d.instrument_key] += 1
            if d.instrument_key not in owner_pan_by_inst:
                owner_pan_by_inst[d.instrument_key] = (
                    effective_pan_by_key.get(d.account_key) or assumed_pan
                )
        for snap in filtered_snapshots:
            row_counts_by_inst[snap.instrument_key] += 1
            if snap.instrument_key not in owner_pan_by_inst:
                owner_pan_by_inst[snap.instrument_key] = (
                    effective_pan_by_key.get(snap.account_key) or assumed_pan
                )

        for ikey, count in sorted(row_counts_by_inst.items()):
            inst = parsed.instruments.get(ikey)
            if inst is None:
                continue
            inst_ccy = normalize_currency(inst.currency)
            if is_foreign_isin(inst.isin) and inst_ccy == "INR":
                foreign_isin_names.add(f"{inst.name} ({inst.isin})")
            if ikey in internal_pins or inst.different_share:
                continue
            if inst.kind not in ("equity", "etf"):
                continue

            # E*TRADE Cash Transactions names companies without tickers: match against existing
            # USD holdings (or ask to import BenefitHistory first / save separately).
            if (
                parsed.source_kind == "etrade_cash_transactions"
                and inst_ccy != "INR"
                and not inst.ticker
                and not inst.isin
            ):
                if ikey in inst_pins or ikey in inst_answered_different:
                    continue
                cands = usd_equity_candidates_for_owner(
                    conn,
                    owner_pan=owner_pan_by_inst.get(ikey),
                    company_name=inst.name,
                )
                if cands:
                    first_c = cands[0]
                    has_token_hit = any(
                        company_tokens_match_candidate(
                            inst.name, cand_ticker=c.ticker, cand_name=c.name
                        )
                        for c in cands
                    )
                    instrument_questions.append(
                        InstrumentMatchQuestion(
                            instrument_key=ikey,
                            ticker=None,
                            incoming_name=inst.name,
                            incoming_isin=None,
                            kind=inst.kind,
                            question_kind="company_name_matches_foreign_share",
                            prompt=(
                                f"Cash Transactions names '{inst.name}' without a ticker. "
                                "Choose which USD holding it belongs to, or save it as a separate "
                                "share."
                            ),
                            candidate_instrument_id=first_c.instrument_id,
                            candidate_name=first_c.name,
                            candidate_isin=first_c.isin,
                            candidate_exchange=first_c.exchange,
                            row_count=count,
                            candidates=tuple(cands),
                            blocking=has_token_hit,
                        )
                    )
                else:
                    instrument_questions.append(
                        InstrumentMatchQuestion(
                            instrument_key=ikey,
                            ticker=None,
                            incoming_name=inst.name,
                            incoming_isin=None,
                            kind=inst.kind,
                            question_kind="company_name_needs_holding",
                            prompt=(
                                f"Cash Transactions names '{inst.name}' without a ticker, and no "
                                "USD holding is in the ledger yet. Import BenefitHistory.xlsx "
                                "first (or drop it in the same batch), or choose 'Save as a "
                                "separate share'."
                            ),
                            candidate_instrument_id=None,
                            candidate_name=None,
                            candidate_isin=None,
                            candidate_exchange=None,
                            row_count=count,
                            candidates=(),
                            blocking=False,
                        )
                    )
                continue

            if not inst.ticker:
                continue
            # Non-INR ticker without ISIN: check (1) an existing non-INR row with the same ticker
            # and an ISIN whenever no ISIN-less row exists OR the existing ISIN-less row has no
            # active events for this owner (e.g. another household member created it), and (2) any
            # tickerless USD company saved earlier (only when no ISIN-less ticker row exists yet).
            if inst_ccy != "INR":
                if (
                    not inst.isin
                    and ikey not in inst_pins
                    and ikey not in inst_answered_different
                ):
                    inst_owner = owner_pan_by_inst.get(ikey)
                    existing_no_isin = _find_existing_instrument(conn, inst)
                    owner_holds_no_isin = False
                    if existing_no_isin is not None and inst_owner:
                        owner_holds_no_isin = (
                            conn.execute(
                                """
                                SELECT 1 FROM ledger_events le
                                JOIN accounts a ON a.id = le.account_id
                                WHERE le.instrument_id = ?
                                  AND a.status = 'active'
                                  AND upper(trim(coalesce(a.owner_pan, ''))) = ?
                                  AND le.event_type != 'REVERSAL'
                                  AND NOT EXISTS (
                                      SELECT 1 FROM ledger_events rev
                                      WHERE rev.event_type = 'REVERSAL'
                                        AND rev.related_event_id = le.id
                                  )
                                LIMIT 1
                                """,
                                (int(existing_no_isin["id"]), inst_owner),
                            ).fetchone()
                            is not None
                        )
                    if existing_no_isin is None or (inst_owner is not None and not owner_holds_no_isin):
                        from chavanni.core.ledger.listing import _normalize_ticker

                        want_t = _normalize_ticker(inst.ticker)
                        # Instruments are shared across owners in the ledger: ask whoever owns the
                        # ISIN-bearing share so another owner's ISIN-less row never hijacks sales.
                        isin_query_rows = conn.execute(
                            """
                            SELECT DISTINCT i.id, i.name, i.ticker, i.isin, i.exchange, i.currency
                            FROM instruments i
                            WHERE i.kind IN ('equity', 'etf')
                              AND upper(trim(coalesce(i.currency, 'INR'))) = ?
                              AND trim(coalesce(i.isin, '')) != ''
                              AND trim(coalesce(i.ticker, '')) != ''
                            ORDER BY i.id
                            """,
                            (inst_ccy,),
                        ).fetchall()
                        isin_rows = [
                            r for r in isin_query_rows if _normalize_ticker(r["ticker"]) == want_t
                        ]
                        if isin_rows:
                            owner_holds_first = False
                            if inst_owner:
                                owner_holds_first = (
                                    conn.execute(
                                        """
                                        SELECT 1 FROM ledger_events le
                                        JOIN accounts a ON a.id = le.account_id
                                        WHERE le.instrument_id = ?
                                          AND a.status = 'active'
                                          AND upper(trim(coalesce(a.owner_pan, ''))) = ?
                                          AND le.event_type != 'REVERSAL'
                                          AND NOT EXISTS (
                                              SELECT 1 FROM ledger_events rev
                                              WHERE rev.event_type = 'REVERSAL'
                                                AND rev.related_event_id = le.id
                                          )
                                        LIMIT 1
                                        """,
                                        (int(isin_rows[0]["id"]), inst_owner),
                                    ).fetchone()
                                    is not None
                                )
                            isin_cands = tuple(
                                InstrumentMatchCandidate(
                                    instrument_id=int(r["id"]),
                                    name=str(r["name"]),
                                    ticker=str(r["ticker"]).strip(),
                                    isin=str(r["isin"]).strip(),
                                    exchange=str(r["exchange"]).strip() if r["exchange"] else None,
                                    currency=inst_ccy,
                                )
                                for r in isin_rows
                            )
                            first_ic = isin_cands[0]
                            where_phrase = (
                                "your existing holding"
                                if owner_holds_first
                                else "a share already in this ledger"
                            )
                            instrument_questions.append(
                                InstrumentMatchQuestion(
                                    instrument_key=ikey,
                                    ticker=inst.ticker,
                                    incoming_name=inst.name,
                                    incoming_isin=None,
                                    kind=inst.kind,
                                    question_kind="company_name_matches_foreign_share",
                                    prompt=(
                                        f"Ticker {inst.ticker} ({inst_ccy}) has no ISIN and matches "
                                        f"{where_phrase} {first_ic.name} ({first_ic.isin}). "
                                        "Are they the same share?"
                                    ),
                                    candidate_instrument_id=first_ic.instrument_id,
                                    candidate_name=first_ic.name,
                                    candidate_isin=first_ic.isin,
                                    candidate_exchange=first_ic.exchange,
                                    row_count=count,
                                    candidates=isin_cands,
                                    blocking=True,
                                )
                            )
                            continue
                    if existing_no_isin is None:
                        tl_cands = find_tickerless_usd_company_matches(
                            conn, owner_pan=inst_owner
                        )
                        if tl_cands:
                            first_tl = tl_cands[0]
                            instrument_questions.append(
                                InstrumentMatchQuestion(
                                    instrument_key=ikey,
                                    ticker=inst.ticker,
                                    incoming_name=inst.name,
                                    incoming_isin=None,
                                    kind=inst.kind,
                                    question_kind="company_name_matches_foreign_share",
                                    prompt=(
                                        f"This file gives {inst.ticker} ({inst_ccy}), and your ledger "
                                        f"has a USD holding without a ticker ({first_tl.name}). "
                                        "Link them or save as a separate share."
                                    ),
                                    candidate_instrument_id=first_tl.instrument_id,
                                    candidate_name=first_tl.name,
                                    candidate_isin=first_tl.isin,
                                    candidate_exchange=first_tl.exchange,
                                    row_count=count,
                                    candidates=tuple(tl_cands),
                                    blocking=True,
                                )
                            )
                continue
            if not inst.isin:
                # If the user already has an ISIN-less holding for this ticker marked not listed
                # in India ("different share"), reuse it without re-asking about the Indian share.
                existing_not_indian = conn.execute(
                    """
                    SELECT metadata FROM instruments
                    WHERE upper(trim(coalesce(ticker, ''))) = ?
                      AND kind = ?
                      AND coalesce(trim(isin), '') = ''
                      AND upper(trim(coalesce(currency, 'INR'))) = ?
                    ORDER BY id LIMIT 1
                    """,
                    (inst.ticker.strip().upper(), inst.kind, inst_ccy),
                ).fetchone()
                if existing_not_indian is not None:
                    try:
                        ex_meta = json.loads(existing_not_indian["metadata"] or "{}")
                    except (TypeError, ValueError):
                        ex_meta = {}
                    if indian_listed_answer(ex_meta if isinstance(ex_meta, dict) else {}) is False:
                        continue
                matches = indian_ticker_matches(conn, inst.ticker, kind=inst.kind)
                if matches:
                    first = matches[0]
                    cand_obj = InstrumentMatchCandidate(
                        instrument_id=int(first["id"]),
                        name=str(first["name"]),
                        ticker=str(first["ticker"]) if first.get("ticker") else inst.ticker,
                        isin=str(first["isin"]),
                        exchange=str(first["exchange"]),
                        currency="INR",
                    )
                    instrument_questions.append(
                        InstrumentMatchQuestion(
                            instrument_key=ikey,
                            ticker=inst.ticker,
                            incoming_name=inst.name,
                            incoming_isin=None,
                            kind=inst.kind,
                            question_kind="ticker_matches_indian_share",
                            prompt=(
                                f"Ticker {inst.ticker} has no ISIN and matches {first['name']} "
                                f"({first['isin']}) on {first['exchange']}. Is this {first['name']}?"
                            ),
                            candidate_instrument_id=int(first["id"]),
                            candidate_name=str(first["name"]),
                            candidate_isin=str(first["isin"]),
                            candidate_exchange=str(first["exchange"]),
                            row_count=count,
                            candidates=(cand_obj,),
                            blocking=True,
                        )
                    )
            elif (
                (is_indian_share_or_etf_isin(inst.isin) or is_foreign_isin(inst.isin))
                and stored_instrument_row_by_isin(conn, inst.isin) is None
            ):
                existing_unlisted = conn.execute(
                    """
                    SELECT id, name, ticker, exchange, metadata
                    FROM instruments
                    WHERE upper(trim(coalesce(ticker, ''))) = ?
                      AND kind = ?
                      AND coalesce(trim(isin), '') = ''
                      AND upper(trim(coalesce(currency, 'INR'))) = ?
                    ORDER BY id LIMIT 1
                    """,
                    (inst.ticker.strip().upper(), inst.kind, inst_ccy),
                ).fetchone()
                if existing_unlisted is not None:
                    try:
                        ex_meta = json.loads(existing_unlisted["metadata"] or "{}")
                    except (TypeError, ValueError):
                        ex_meta = {}
                    if indian_listed_answer(ex_meta if isinstance(ex_meta, dict) else {}) is None:
                        cand_obj = InstrumentMatchCandidate(
                            instrument_id=int(existing_unlisted["id"]),
                            name=str(existing_unlisted["name"]),
                            ticker=str(existing_unlisted["ticker"]) if existing_unlisted["ticker"] else inst.ticker,
                            isin=None,
                            exchange=existing_unlisted["exchange"],
                            currency=inst_ccy,
                        )
                        instrument_questions.append(
                            InstrumentMatchQuestion(
                                instrument_key=ikey,
                                ticker=inst.ticker,
                                incoming_name=inst.name,
                                incoming_isin=inst.isin,
                                kind=inst.kind,
                                question_kind="isin_matches_unlisted_ticker",
                                prompt=(
                                    f"This file gives {inst.name} ({inst.isin}) with ticker "
                                    f"{inst.ticker}, which matches your existing holding "
                                    f"{existing_unlisted['name']} (no ISIN). Are they the same share?"
                                ),
                                candidate_instrument_id=int(existing_unlisted["id"]),
                                candidate_name=str(existing_unlisted["name"]),
                                candidate_isin=None,
                                candidate_exchange=existing_unlisted["exchange"],
                                row_count=count,
                                candidates=(cand_obj,),
                                blocking=True,
                            )
                        )

        adds_something = {d.instrument_key for d in safe_diff_events if d.status != "duplicate"}
        adds_something |= {s.instrument_key for s in filtered_snapshots}
        asked = {q.instrument_key for q in instrument_questions}
        # A share the user picked for rows without an ISIN stays theirs when rows with one give it
        # an ISIN, after which the symbol alone would no longer find it.
        for ikey, inst in parsed.instruments.items():
            if inst.chosen_existing and ikey not in asked:
                if (row := _find_existing_instrument(conn, inst)) is not None:
                    inst_pins.setdefault(ikey, int(row["id"]))
        answered = {*inst_pins, *inst_answered_different}
        _refuse_blank_isin_beside_isin(conn, parsed.instruments, adds_something - answered - asked)

    if run_rsu_cross_file:
        from chavanni.core.rsu import active_vests_for_key

        # Informational FMV cross-check for E*TRADE G&L against existing RSU vests (never modifies
        # stored vest cost).
        gl_fmv_checks = parsed.source_facts.get("etrade_gl_fmv_checks")
        if parsed.source_kind == "etrade_gl" and isinstance(gl_fmv_checks, list):
            default_pan = (
                next((p for p in effective_pan_by_key.values() if p), None) or assumed_pan
            )
            for chk in gl_fmv_checks:
                if not isinstance(chk, dict):
                    continue
                sym = str(chk.get("symbol") or "").strip().upper()
                rsu_key = str(chk.get("rsu_vest_key") or "").strip()
                fmv_text = str(chk.get("fmv") or "").strip()
                if not sym or not rsu_key or not fmv_text:
                    continue
                inst_obj = parsed.instruments.get(f"EQUITY:{sym}")
                if inst_obj is None:
                    continue
                inst_row_chk = _find_existing_instrument(
                    conn, inst_obj, pinned_id=inst_pins.get(inst_obj.instrument_key)
                )
                if inst_row_chk is None:
                    continue
                try:
                    gl_fmv = Decimal(fmv_text)
                except InvalidOperation:
                    continue
                vests = active_vests_for_key(
                    conn,
                    instrument_id=int(inst_row_chk["id"]),
                    vest_key=rsu_key,
                    owner_pan=default_pan,
                )
                for vrow in vests:
                    try:
                        stored_price = Decimal(str(vrow["price"]))
                    except InvalidOperation:
                        continue
                    if stored_price <= Decimal("0"):
                        continue
                    tol = max(Decimal("0.05"), gl_fmv * Decimal("0.01"))
                    if abs(stored_price - gl_fmv) > tol:
                        note = (
                            f"{sym} vest on {chk.get('vest_date', vrow['trade_date'])}: "
                            f"G&L reports Vest Date FMV ${gl_fmv:.2f}, while BenefitHistory "
                            f"recorded ${stored_price:.2f} (existing vest cost was kept)."
                        )
                        if note not in warnings:
                            warnings.append(note)
                            info_notes.append(note)
                        break

    foreign_isin_list = sorted(foreign_isin_names)
    if foreign_isin_list:
        warnings.append(
            "Amounts for non-Indian ISIN holding(s) ("
            + ", ".join(foreign_isin_list)
            + ") have no foreign currency set and will be read as rupees (₹). "
            "Confirm before committing, or set the currency column to USD."
        )

    return ImportPreview(
        last_event_id=last_event_id,
        fd_matches=fd_matches,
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
        warnings=[redact_text(w) for w in warnings],
        info_notes=[redact_text(n) for n in info_notes],
        password_protected=bool(parsed.password_protected),
        existing_account_ids=dict(existing_acc_ids),
        settled_depository=safe_settled,
        depository_groups=safe_groups,
        account_overrides=dict(overrides),
        column_mapping=parsed.column_mapping,
        used_saved_mapping=bool(
            isinstance(parsed.column_mapping, dict)
            and parsed.column_mapping.get("used_saved_mapping")
        ),
        recipe=parsed.recipe,
        account_pins=dict(pins),
        instrument_pins=dict(inst_pins),
        instrument_questions=instrument_questions,
        foreign_isin_rupee_confirmation_needed=bool(foreign_isin_list),
        foreign_isin_instruments=foreign_isin_list,
        transcribed_by_agent=parsed.transcribed_by_agent,
        cancelled=cancelled,
        cancelled_event_ids=tuple(int(row["id"]) for row in cancelled_rows),
        source_facts=dict(parsed.source_facts),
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
    account_overrides: Mapping[str, int] | None = None,
    account_pins: Mapping[str, int] | None = None,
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
            account_overrides=account_overrides or {},
            account_pins=account_pins or {},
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


def _delta_words(change: Decimal, kind: str | None = None) -> str:
    if kind in CASH_LEDGER_KINDS:
        def money(v: Decimal) -> str:
            places = 0 if v == v.to_integral_value() else 2
            return format_inr(v, places)

        if change > Decimal("0"):
            return f"adds {money(change)}"
        if change < Decimal("0"):
            return f"removes {money(abs(change))}"
        return "leaves the balance unchanged"
    if change > Decimal("0"):
        return f"adds {format_units(change)} units"
    if change < Decimal("0"):
        return f"removes {format_units(abs(change))} units"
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
    # The records are compared on the last settled day, before any later debit on the statement, so
    # they can hold more than the statement. No more than the statement's own units are explained.
    known = min(units, explained)
    return f"Statement says {format_units(units)} units, {format_units(known)} already in your records."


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
    account_overrides: Mapping[str, int] | None = None,
    confirmations: Mapping[str, str] | None = None,
    account_pins: Mapping[str, int] | None = None,
    info_notes: list[str] | None = None,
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
        account_overrides=dict(account_overrides or {}),
        account_pins=dict(account_pins or {}),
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
    relevant_ids = _with_corporate_action_counterparts(
        conn,
        {
            int(row.instrument_id)
            for row in incoming_rows
            if row.instrument_id is not None
        }
        | {int(iid) for _pan, iid in potential.values() if iid is not None},
    )
    dry_confirmations: dict[str, str] = {}
    overrides = account_overrides or {}
    pins = account_pins or {}
    requested = confirmations or {}
    for acc in parsed.accounts:
        if acc.account_key in overrides or acc.account_key in pins:
            pan = requested.get(acc.account_key) or acc.detected_pan
        else:
            pan = effective_pan_by_key.get(acc.account_key) or assumed_pan
        if pan:
            dry_confirmations[acc.account_key] = str(pan).upper()

    own_sources = own_demat_credit_sources(incoming_rows, load_accounts(conn))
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
        existing_ids = _with_corporate_action_counterparts(conn, existing_ids)
        before_ledger = (
            load_ledger(conn, as_of=as_of, instrument_ids=sorted(existing_ids))
            if existing_ids and not already_imported
            else None
        )
        after_capture: dict[str, tuple[object | None, dict[int, int]]] = {}

        def _capture_after(kind: str) -> Callable[[_RunOutcome], None]:
            def capture(out: _RunOutcome) -> None:
                ids = set(existing_ids)
                if any(inst.fd_account_key for inst in parsed.instruments.values()):
                    ids.update(int(row[0]) for row in conn.execute(
                        "SELECT DISTINCT instrument_id FROM ledger_events WHERE import_file_id = ?",
                        (out.result.import_file_id,),
                    ))
                for inst in parsed.instruments.values():
                    row = _find_existing_instrument(conn, inst)
                    if row is not None:
                        ids.add(int(row["id"]))
                ids = _with_corporate_action_counterparts(conn, ids)
                file_id = out.result.import_file_id
                after_ledger = (
                    load_ledger(
                        conn, as_of=as_of, instrument_ids=sorted(ids), preview_import_file_id=file_id
                    )
                    if ids else None
                )
                new_rows: dict[int, int] = {}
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
            account_overrides=overrides,
            account_pins=pins,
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
                account_overrides=overrides,
                account_pins=pins,
            )
        else:
            skip_out = add_out

        # Each ledger is kept beside its replay, so its id stays its own.
        replays: dict[int, tuple[Ledger, ReplayResult]] = {}

        def _replay_of(ledger_obj: Ledger) -> ReplayResult:
            """The replay of one ledger of this preview, worked out once: every note reads it."""
            if id(ledger_obj) not in replays:
                replays[id(ledger_obj)] = (ledger_obj, replay_lots(ledger_obj))
            return replays[id(ledger_obj)][1]

        moves_in: dict[int, list[MatchedMove]] | None = None

        def _recorded_cost_source(event_ids: list[int | None]) -> str | None:
            """The own accounts whose recorded transfers out give every credit its cost, if they do."""
            nonlocal moves_in
            ledger_after = after_capture["add"][0] if "add" in after_capture else None
            if ledger_after is None or not event_ids:
                return None
            if moves_in is None:
                moves_in = moves_by_credit(_replay_of(ledger_after).matched_moves)
            sources: list[str] = []
            events = {ev.id: ev for ev in ledger_after.events}
            for event_id in event_ids:
                moves = moves_in.get(event_id) if event_id is not None else None
                if not moves:
                    return None
                for move in moves:
                    if not move.cost_known:
                        return None
                    acc = ledger_after.accounts[events[move.out_event_id].account_id]
                    label = format_account_label(acc.institution, acc.external_id, acc.kind)
                    if label not in sources:
                        sources.append(label)
            return ", ".join(sources)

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
            suggested_answer: str | None = None
            cost_from: str | None = None
            if needs_question:
                dropped = [r for r in dep_rows if r.row_index not in set(skip_ids)]
                qkind = group_question_kind(dep_rows, dropped)
                if qkind == QUESTION_CREDIT:
                    cost_from = _recorded_cost_source(
                        [
                            add_out.inserted_event_ids.get(r.row_index)
                            for r in (dropped or dep_rows)
                        ]
                    )
                base_reason = group_reason(
                    ginfo.instrument_name, qkind, add_change - skip_change, cost_from=cost_from
                )
                reason = f"{base_reason} {_change_sentence(add_change, skip_change)}"
                if qkind == QUESTION_CREDIT and own_sources and before_ledger is not None:
                    own_rows = [r for r in (dropped or dep_rows) if r.row_index in own_sources]
                    # Only when the file says nothing else about this share, such as a bonus.
                    if own_rows and len(own_rows) == len(dep_rows):
                        own_accounts = {
                            own_sources[r.row_index].id: own_sources[r.row_index]
                            for r in own_rows
                        }
                        if own_demat_held_units(
                            before_ledger,
                            [
                                (
                                    own_sources[r.row_index].id,
                                    r.event.trade_date,
                                    abs(r.event.quantity),
                                )
                                for r in own_rows
                            ],
                            ginfo.instrument_id,
                        ):
                            suggested_answer = "skip"
                            labels = [
                                format_account_label(a.institution, a.external_id, a.kind)
                                for a in own_accounts.values()
                            ]
                            reason = own_demat_question_reason(
                                ginfo.instrument_name,
                                add_change - skip_change,
                                ", ".join(labels),
                            )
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
                suggested_answer=suggested_answer,
                add_keeps_cost=cost_from is not None,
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
                    label = format_account_label(acc.institution, acc.external_id, acc.kind) if acc else "account"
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
                                    f"removes {format_units(removed)} units it added before, because your "
                                    f"other records now explain them ({_statement_note(q, explained)} It now adds {format_units(added)} units.)"
                                )
                                lines.append((None, line, "lowered", removed))
                            else:
                                line = (
                                    f"Opening balance in {label} for {name} on {ev.trade_date.isoformat()}: "
                                    f"adds {format_units(-removed)} more units ({_statement_note(q, explained)} "
                                    f"It now adds {format_units(added)} units.)"
                                )
                                lines.append((None, line, "raised", -removed))
                    else:
                        if added <= ZERO_DEC:
                            # A statement balance only ever adds units; it never removes any.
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
                                f"{_statement_note(q, explained)} Adds {format_units(added)} units."
                            )
                        else:
                            line = (
                                f"Opening balance in {label} for {name} on {ev.trade_date.isoformat()}: "
                                f"adds {format_units(added)} units."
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
                                    statement_explained=(
                                        min(after_ev.statement_units, after_ev.statement_explained)
                                        if after_ev.statement_units is not None
                                        and after_ev.statement_explained is not None
                                        else after_ev.statement_explained
                                    ),
                                )
                            break

            def _unit_map(ledger_obj) -> dict[tuple[str | None, int], Decimal]:
                if ledger_obj is None:
                    return {}
                rep = _replay_of(ledger_obj)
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
                op_lines = _opening_warning_lines(add_lines)
                warnings.extend(op_lines)
                if info_notes is not None and add_lines and all(
                    kind == "unchanged" for _, _, kind, _ in add_lines
                ):
                    info_notes.extend(op_lines)
                    # When 100% of opening balances are already counted in the ledger (zero
                    # unexplained opening units added), the generic period-opening parser note is
                    # purely informational rather than a blocking uncertainty.
                    for w in warnings:
                        if w.startswith(
                            "One or more schemes have an Opening Unit Balance from before the statement start date;"
                        ):
                            info_notes.append(w)
            affected: list[tuple[str, Decimal, Decimal, str | None]] = []
            for k in sorted(keys, key=lambda x: (x[0] or "", x[1])):
                d_add = add_units.get(k, ZERO_DEC) - before_units.get(k, ZERO_DEC)
                d_skip = skip_units.get(k, ZERO_DEC) - before_units.get(k, ZERO_DEC)
                if d_add == 0 and d_skip == 0:
                    continue
                name = "holding"
                kind = None
                any_ledger = add_ledger or skip_ledger
                if any_ledger is not None and k[1] in any_ledger.instruments:
                    inst_obj = any_ledger.instruments[k[1]]
                    name = inst_obj.name
                    kind = inst_obj.kind
                affected.append((name, d_add, d_skip, kind))
            if len(affected) <= 5:
                for name, d_add, d_skip, kind in affected:
                    if d_add == d_skip:
                        if d_add == ZERO_DEC:
                            note = f"Holdings unchanged for {name}."
                        else:
                            note = f"Holdings for {name}: {_delta_words(d_add, kind)}."
                        warnings.append(note)
                        if info_notes is not None:
                            info_notes.append(note)
                    else:
                        warnings.append(
                            f"Holdings for {name}: if added, {_delta_words(d_add, kind)}; "
                            f"if skipped, {_delta_words(d_skip, kind)}."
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

                if all(a == s for _, a, s, _k in affected):
                    note = f"Holdings change: {_counts([a for _, a, _s, _k in affected])}."
                    warnings.append(note)
                    if info_notes is not None:
                        info_notes.append(note)
                else:
                    warnings.append(
                        "Holdings change: if added, "
                        f"{_counts([a for _, a, _s, _k in affected])}; if skipped, "
                        f"{_counts([s for _, _a, s, _k in affected])}."
                    )
            before_messages = (
                set(statement_bonus_preview_messages(before_ledger, _replay_of(before_ledger)))
                if before_ledger is not None
                else set()
            )
            if add_ledger is not None:
                for text in statement_bonus_preview_messages(add_ledger, _replay_of(add_ledger)):
                    if text not in before_messages:
                        warnings.append(text)
            before_share_notes = (
                set(share_action_statement_notes(before_ledger, _replay_of(before_ledger)).values())
                if before_ledger is not None
                else set()
            )
            if add_ledger is not None:
                add_share_notes = share_action_statement_notes(add_ledger, _replay_of(add_ledger))
                for text in dict.fromkeys(add_share_notes.values()):
                    if text not in before_share_notes:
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


def _run_with_saved_pdf_passwords(
    conn: sqlite3.Connection,
    config: Config,
    raw_bytes: bytes,
    filename: str,
    password: str | None,
    fn,
):
    """Run ``fn(pw)`` and, on PasswordRequiredError for a PDF without a password, retry cas_password* secrets."""
    try:
        return fn(password), None
    except PasswordRequiredError as first_exc:
        if password or not (filename.lower().endswith(".pdf") or raw_bytes.lstrip()[:5] == b"%PDF-"):
            raise
        secret_names = [n for n in list_secret_names(conn) if n.startswith("cas_password")]
        for sname in secret_names:
            try:
                cand_pw = get_secret(conn, config, sname)
            except Exception:  # try the other saved passwords
                cand_pw = None
            if not cand_pw:
                continue
            try:
                return fn(cand_pw), sname
            except PasswordRequiredError:
                continue
        raise first_exc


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
    account_overrides: Mapping[str, int] | None = None,
    mapping: Mapping[str, object] | None = None,
    recipe_id: str | None = None,
    account_pins: Mapping[str, int] | None = None,
    fd_instrument_pins: Mapping[str, int] | None = None,
    instrument_pins: Mapping[str, int] | None = None,
    instrument_answers: Mapping[str, str] | None = None,
    is_reread: bool = False,
) -> ImportPreview:
    """Run preview_import, automatically trying saved cas_password* secrets on PasswordRequiredError."""
    prev, unlocked_name = _run_with_saved_pdf_passwords(
        conn,
        config,
        raw_bytes,
        filename,
        password,
        lambda pw: preview_import(
            conn,
            raw_bytes,
            filename,
            password=pw,
            source_kind=source_kind,
            force_reparse=force_reparse,
            pan_confirmations=pan_confirmations,
            account_overrides=account_overrides,
            mapping=mapping,
            recipe_id=recipe_id,
            account_pins=account_pins,
            fd_instrument_pins=fd_instrument_pins,
            instrument_pins=instrument_pins,
            instrument_answers=instrument_answers,
            is_reread=is_reread,
        ),
    )
    if unlocked_name is not None:
        prev.unlocked_by_saved_secret = True
        unlock_note = f"Unlocked using saved secret '{unlocked_name}'."
        prev.warnings.append(unlock_note)
        prev.info_notes.append(unlock_note)
    return prev


def parse_import_with_auto_unlock(
    conn: sqlite3.Connection,
    config: Config,
    raw_bytes: bytes,
    filename: str,
    *,
    password: str | None = None,
    source_kind: str | None = None,
    mapping: Mapping[str, object] | None = None,
    recipe_id: str | None = None,
) -> tuple[ParsedStatement, bool, str | None]:
    """Parse bytes outside `write_tx`, trying saved `cas_password*` secrets on PasswordRequiredError.

    Preserves `detect_and_parse` field-length validation and returns
    `(parsed, unlocked_by_saved_secret, unlocked_secret_name)`.
    """
    parsed, unlocked_name = _run_with_saved_pdf_passwords(
        conn,
        config,
        raw_bytes,
        filename,
        password,
        lambda pw: detect_and_parse(
            raw_bytes,
            filename,
            password=pw,
            source_kind=source_kind,
            mapping=mapping,
            recipe_id=recipe_id,
            conn=conn,
        ),
    )
    return parsed, unlocked_name is not None, unlocked_name


