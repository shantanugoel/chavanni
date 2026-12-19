"""National Pension System (NPS) holdings model, validation and ledger helpers.

NPS is stored with the existing ledger tables, without a schema change:

- one instrument of kind ``nps`` per scheme (scheme code in ``ticker`` and in metadata,
  pension fund manager in ``amc`` and metadata, asset class E/C/G/A where known and tier I/II
  in metadata);
- one account of kind ``nps`` per PRAN and tier (institution ``NPS Tier I`` / ``NPS Tier II``,
  external id the 12-character PRAN);
- contributions as ``BUY`` events with units and employee / employer / voluntary amounts in
  ``detail``;
- scheme changes as a non-taxable ``TRANSFER_OUT`` plus one ``TRANSFER_IN`` per source lot,
  carrying cost and acquisition date, marked ``nps_scheme_change``;
- charges taken by cancelling units as a ``TRANSFER_OUT`` marked ``nps_charge``.

NPS tax is not supported. Withdrawals, exit/annuity tax and Tier II sales never produce a
capital-gains figure; the tax report shows ``NPS_TAX_NOTE`` instead.
"""

from __future__ import annotations

import json
import re
import sqlite3
import unicodedata
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from chavanni.core.clock import today_ist
from chavanni.core.db.connect import write_tx
from chavanni.core.secrets import mask_pran

NPS_KIND = "nps"
NPS_ACCOUNT_KIND = "nps"
NPS_TAX_NOTE = "NPS tax isn't supported yet"
NPS_TIERS = ("I", "II")
NPS_ASSET_CLASSES = ("E", "C", "G", "A")
NPS_TIER_INSTITUTIONS = {"I": "NPS Tier I", "II": "NPS Tier II"}

SCHEME_CODE_RE = re.compile(r"^[A-Z0-9][A-Z0-9._-]{1,31}$", re.ASCII)
PRAN_RE = re.compile(r"^[A-Z0-9]{12}$", re.ASCII)
_PAISE = Decimal("0.01")
_PRICE_QUANTUM = Decimal("0.00000001")
MAX_NPS_NAME_LENGTH = 200
MAX_NPS_MANAGER_LENGTH = 120


def _has_control_chars(text: str) -> bool:
    return any(unicodedata.category(ch).startswith("C") for ch in text)


def normalize_scheme_name(value: object) -> str | None:
    """Optional display name for an NPS scheme: bounded length and no control characters."""
    if value is None:
        return None
    raw = str(value)
    if _has_control_chars(raw):
        raise NpsValidationError("The NPS scheme name can't contain control characters.")
    text = " ".join(raw.split())
    if not text:
        return None
    if len(text) > MAX_NPS_NAME_LENGTH:
        raise NpsValidationError(
            f"The NPS scheme name is too long (max {MAX_NPS_NAME_LENGTH} characters)."
        )
    return text


def parse_nps_nav(value: object) -> Decimal:
    """The one NAV validator for feed, manual entry, CSV and archive rows.

    Uses the same plain-decimal bounds as other manual prices: ASCII digits with an optional
    decimal point, at most 15 digits before the point and 8 after, no exponents/underscores, and
    above zero.
    """
    from chavanni.core.ledger.mutations import parse_event_decimal

    try:
        nav = parse_event_decimal("NAV", str(value).strip())
    except (ValueError, InvalidOperation) as exc:
        raise NpsValidationError(str(exc)) from exc
    if nav <= Decimal("0"):
        raise NpsValidationError("NAV must be greater than zero.")
    return nav


@dataclass(frozen=True, slots=True)
class NpsDetails:
    """What makes one NPS scheme instrument identifiable."""

    scheme_code: str
    pension_fund_manager: str
    asset_class: str | None
    tier: str

    @property
    def locked(self) -> bool:
        """Tier I is locked until retirement rules apply; no screen suggests taking money out."""
        return self.tier == "I"

    def as_metadata(self) -> dict[str, str]:
        out = {
            "scheme_code": self.scheme_code,
            "pension_fund_manager": self.pension_fund_manager,
            "tier": self.tier,
        }
        if self.asset_class:
            out["asset_class"] = self.asset_class
        return out


class NpsValidationError(ValueError):
    """An NPS entry is not acceptable; the message is safe to show."""


def normalize_pran(value: object) -> str:
    """Validate and normalise a PRAN (12 alphanumeric characters)."""
    text = str(value or "").strip().upper().replace(" ", "")
    if not text:
        raise NpsValidationError("A PRAN is required.")
    if not PRAN_RE.match(text):
        raise NpsValidationError(
            f"PRAN must be 12 letters or digits (got '{mask_pran(text) if len(text) > 4 else text}')."
        )
    if not any(ch.isdigit() for ch in text):
        raise NpsValidationError("PRAN must contain digits.")
    return text


def normalize_nps_tier(value: object) -> str:
    """Return ``I`` or ``II`` for the ways a user writes the tier."""
    text = str(value or "").strip().upper().replace("-", " ").replace("_", " ")
    text = " ".join(text.split())
    if text in ("I", "1", "TIER I", "TIER 1", "TIER1", "T1"):
        return "I"
    if text in ("II", "2", "TIER II", "TIER 2", "TIER2", "T2"):
        return "II"
    raise NpsValidationError("NPS tier must be I or II (Tier I or Tier II).")


def normalize_asset_class(value: object) -> str | None:
    """Return ``E``/``C``/``G``/``A`` or None when not known."""
    text = str(value or "").strip().upper()
    if not text:
        return None
    if text.startswith("SCHEME "):
        text = text[7:].strip()
    if text not in NPS_ASSET_CLASSES:
        raise NpsValidationError("NPS asset class must be E, C, G or A (or left blank if unknown).")
    return text


def normalize_scheme_code(value: object) -> str:
    text = str(value or "").strip().upper()
    if not text:
        raise NpsValidationError("NPS scheme code is required.")
    if not SCHEME_CODE_RE.match(text):
        raise NpsValidationError(
            "NPS scheme code must be 2-32 letters, digits, dots, dashes or underscores."
        )
    return text


def normalize_manager(value: object) -> str:
    raw = str(value or "")
    if _has_control_chars(raw):
        raise NpsValidationError("The NPS pension fund manager name can't contain control characters.")
    text = " ".join(raw.split())
    if not text:
        raise NpsValidationError("The NPS pension fund manager is required.")
    if len(text) > MAX_NPS_MANAGER_LENGTH:
        raise NpsValidationError(
            f"The NPS pension fund manager name is too long (max {MAX_NPS_MANAGER_LENGTH})."
        )
    return text


def parse_nps_metadata(
    *,
    scheme_code: object,
    pension_fund_manager: object,
    asset_class: object = None,
    tier: object,
) -> NpsDetails:
    return NpsDetails(
        scheme_code=normalize_scheme_code(scheme_code),
        pension_fund_manager=normalize_manager(pension_fund_manager),
        asset_class=normalize_asset_class(asset_class),
        tier=normalize_nps_tier(tier),
    )


def nps_details_from_metadata(
    metadata: Mapping[str, object] | None, *, ticker: str | None = None, amc: str | None = None
) -> NpsDetails | None:
    """Best-effort read of an NPS instrument's metadata; None if it is not a usable NPS scheme."""
    meta = metadata if isinstance(metadata, Mapping) else {}
    try:
        return parse_nps_metadata(
            scheme_code=meta.get("scheme_code") or ticker or "",
            pension_fund_manager=meta.get("pension_fund_manager") or amc or "",
            asset_class=meta.get("asset_class"),
            tier=meta.get("tier") or "",
        )
    except NpsValidationError:
        return None


def nps_details_for_instrument(inst: Any) -> NpsDetails | None:
    if getattr(inst, "kind", None) != NPS_KIND:
        return None
    return nps_details_from_metadata(
        getattr(inst, "metadata", None), ticker=getattr(inst, "ticker", None), amc=getattr(inst, "amc", None)
    )


def nps_account_tier(account: Any) -> str | None:
    kind = getattr(account, "kind", None)
    institution = getattr(account, "institution", "") or ""
    if kind != NPS_ACCOUNT_KIND:
        return None
    low = " ".join(str(institution).strip().lower().split())
    if low in ("nps tier i", "nps tier 1", "tier i", "tier 1"):
        return "I"
    if low in ("nps tier ii", "nps tier 2", "tier ii", "tier 2"):
        return "II"
    return None


def nps_account_institution(tier: str) -> str:
    return NPS_TIER_INSTITUTIONS[normalize_nps_tier(tier)]


def nps_default_scheme_name(
    manager: str, asset_class: str | None, tier: str
) -> str:
    asset = f"Scheme {asset_class}" if asset_class else "Scheme"
    return f"{manager} NPS {asset} - Tier {tier}"


def _optional_text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _parse_decimal(label: str, value: object) -> Decimal:
    from chavanni.core.ledger.mutations import parse_event_decimal

    number = parse_event_decimal(label, str(value).strip())
    return number


def _plain_decimal(value: Decimal) -> str:
    from chavanni.core.ledger.mutations import _plain_decimal as plain

    return plain(value)


def validate_nps_contribution_amounts(
    *,
    event_type: str,
    total: Decimal,
    employee_amount: object = None,
    employer_amount: object = None,
    voluntary_amount: object = None,
) -> dict[str, str]:
    """Validate optional employee / employer / voluntary parts of an NPS contribution.

    When any part is given, the three parts are stored and must add up to the contribution
    total. Leaving all blank stores no split (the whole amount is the contribution).
    """
    emp_text = _optional_text(employee_amount)
    emplr_text = _optional_text(employer_amount)
    vol_text = _optional_text(voluntary_amount)
    if not (emp_text or emplr_text or vol_text):
        return {}
    if str(event_type or "").strip().upper() != "BUY":
        raise NpsValidationError(
            "Employee, employer and voluntary amounts apply only to NPS contributions (BUY)."
        )
    from chavanni.core.ledger.mutations import parse_event_decimal

    parts: dict[str, Decimal] = {}
    for key, text, label in (
        ("employee_amount", emp_text, "employee amount"),
        ("employer_amount", emplr_text, "employer amount"),
        ("voluntary_amount", vol_text, "voluntary amount"),
    ):
        if text is None:
            parts[key] = Decimal("0")
            continue
        try:
            num = parse_event_decimal(label, text)
        except (ValueError, InvalidOperation) as exc:
            raise NpsValidationError(str(exc)) from exc
        parts[key] = num
    total_parts = parts["employee_amount"] + parts["employer_amount"] + parts["voluntary_amount"]
    if total_parts != total:
        raise NpsValidationError(
            "The employee, employer and voluntary amounts "
            f"({_plain_decimal(total_parts)}) must add up to the total amount "
            f"({_plain_decimal(total)})."
        )
    return {key: _plain_decimal(value) for key, value in parts.items()}


def find_nps_instrument(conn: sqlite3.Connection, details: NpsDetails) -> sqlite3.Row | None:
    """Find the instrument for this scheme code and tier (same code on the other tier is separate)."""
    for cand in conn.execute(
        "SELECT * FROM instruments WHERE kind = ? ORDER BY id", (NPS_KIND,)
    ):
        try:
            meta = json.loads(cand["metadata"] or "{}")
        except (TypeError, ValueError):
            meta = {}
        existing = nps_details_from_metadata(
            meta if isinstance(meta, dict) else {},
            ticker=cand["ticker"],
            amc=cand["amc"],
        )
        if (
            existing is not None
            and existing.scheme_code == details.scheme_code
            and existing.tier == details.tier
        ):
            return cand
    return None


def find_or_create_nps_instrument(
    conn: sqlite3.Connection,
    details: NpsDetails,
    *,
    name: str | None = None,
) -> int:
    """Return the one instrument for this scheme code and tier, creating it when missing.

    A scheme's existing pension fund manager or known asset class is never silently changed by a
    contribution; use the same manager/class or a different scheme code.
    """
    clean_name = normalize_scheme_name(name)
    row = find_nps_instrument(conn, details)
    if row is not None:
        existing = nps_details_from_metadata(
            json.loads(row["metadata"] or "{}") if row["metadata"] else {},
            ticker=row["ticker"],
            amc=row["amc"],
        )
        if existing is not None:
            if existing.pension_fund_manager.strip().casefold() != details.pension_fund_manager.strip().casefold():
                raise NpsValidationError(
                    f"Scheme {details.scheme_code} is already recorded with pension fund manager "
                    f"'{existing.pension_fund_manager}'. Use that manager or enter a different scheme code."
                )
            if (
                existing.asset_class
                and details.asset_class
                and existing.asset_class != details.asset_class
            ):
                raise NpsValidationError(
                    f"Scheme {details.scheme_code} is already recorded as asset class "
                    f"{existing.asset_class}. Use that asset class or enter a different scheme code."
                )
        # Fill in metadata that an older row did not have, without changing the user's name.
        merged = dict(existing.as_metadata() if existing else {})
        merged.update(details.as_metadata())
        if existing is not None:
            merged["pension_fund_manager"] = existing.pension_fund_manager
            merged["asset_class"] = existing.asset_class or details.asset_class
            if not merged.get("asset_class"):
                merged.pop("asset_class", None)
        conn.execute(
            """
            UPDATE instruments SET
                ticker = COALESCE(NULLIF(ticker, ''), ?),
                amc = COALESCE(NULLIF(amc, ''), ?),
                category = COALESCE(NULLIF(category, ''), 'NPS'),
                sub_category = COALESCE(NULLIF(sub_category, ''), ?),
                metadata = ?
            WHERE id = ?
            """,
            (
                details.scheme_code,
                details.pension_fund_manager,
                f"Tier {details.tier}",
                json.dumps(merged, sort_keys=True),
                int(row["id"]),
            ),
        )
        return int(row["id"])
    display_name = clean_name or nps_default_scheme_name(
        details.pension_fund_manager, details.asset_class, details.tier
    )
    cur = conn.execute(
        """
        INSERT INTO instruments (
            kind, isin, amfi_code, ticker, exchange, name, amc, category, sub_category,
            currency, metadata
        ) VALUES (?, NULL, NULL, ?, NULL, ?, ?, 'NPS', ?, 'INR', ?)
        """,
        (
            NPS_KIND,
            details.scheme_code,
            display_name,
            details.pension_fund_manager,
            f"Tier {details.tier}",
            json.dumps(details.as_metadata(), sort_keys=True),
        ),
    )
    return int(cur.lastrowid)


def find_nps_account(
    conn: sqlite3.Connection, pan: str, pran: str, tier: str
) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT * FROM accounts
        WHERE kind = ? AND institution = ? AND external_id = ? AND status = 'active'
        """,
        (NPS_ACCOUNT_KIND, nps_account_institution(tier), pran),
    ).fetchone()


def find_or_create_nps_account(
    conn: sqlite3.Connection,
    *,
    pan: str,
    pran: str,
    tier: str,
    now: str,
) -> int:
    """One NPS account per PRAN and tier, owned by the PAN."""
    clean_pran = normalize_pran(pran)
    from chavanni.core.log_redaction import register_known_pran

    register_known_pran(clean_pran)
    clean_tier = normalize_nps_tier(tier)
    clean_pan = str(pan or "").strip().upper()
    if not clean_pan:
        raise NpsValidationError("A PAN is required for an NPS account.")
    same_pran = conn.execute(
        """
        SELECT id, owner_pan FROM accounts
        WHERE kind = ? AND external_id = ? AND status = 'active'
        ORDER BY id
        """,
        (NPS_ACCOUNT_KIND, clean_pran),
    ).fetchall()
    for other in same_pran:
        if other["owner_pan"] and str(other["owner_pan"]).upper() != clean_pan:
            raise NpsValidationError("This PRAN already belongs to another PAN.")
    row = find_nps_account(conn, clean_pan, clean_pran, clean_tier)
    if row is not None:
        if row["owner_pan"] is None:
            conn.execute(
                "UPDATE accounts SET owner_pan = ?, owner_confirmed_at = ? WHERE id = ?",
                (clean_pan, now, int(row["id"])),
            )
        return int(row["id"])
    existing_any = conn.execute(
        """
        SELECT owner_pan FROM accounts
        WHERE kind = ? AND institution = ? AND external_id = ? AND status = 'active'
        """,
        (NPS_ACCOUNT_KIND, nps_account_institution(clean_tier), clean_pran),
    ).fetchone()
    if existing_any is not None:
        return int(existing_any["id"])
    cur = conn.execute(
        """
        INSERT INTO accounts (
            kind, institution, external_id, owner_pan, holding_pattern,
            owner_confirmed_at, status, created_at
        ) VALUES (?, ?, ?, ?, 'single', ?, 'active', ?)
        """,
        (
            NPS_ACCOUNT_KIND,
            nps_account_institution(clean_tier),
            clean_pran,
            clean_pan,
            now,
            now,
        ),
    )
    return int(cur.lastrowid)


def _normalize_amount(value: object, label: str, *, default: Decimal | None = None) -> Decimal:
    text = _optional_text(value)
    if text is None:
        if default is None:
            raise NpsValidationError(f"{label} is required.")
        return default
    number = _parse_decimal(label, text)
    if number < Decimal("0"):
        raise NpsValidationError(f"{label} can't be negative.")
    return number


def record_nps_contribution(
    conn: sqlite3.Connection,
    *,
    pan: str,
    pran: str,
    tier: str,
    scheme_code: str,
    pension_fund_manager: str,
    asset_class: str | None,
    name: str | None,
    trade_date: date,
    quantity: Decimal,
    price: Decimal,
    amount: Decimal,
    fees: Decimal,
    employee_amount: object,
    employer_amount: object,
    voluntary_amount: object,
    now: str,
) -> dict[str, object]:
    """Add an NPS contribution as a BUY event with units and its split in detail.

    Must run inside the caller's write transaction.
    """
    from chavanni.core.ledger.mutations import insert_manual_event, validate_event_values

    details = parse_nps_metadata(
        scheme_code=scheme_code,
        pension_fund_manager=pension_fund_manager,
        asset_class=asset_class,
        tier=tier,
    )
    normalize_scheme_name(name)  # validate even when an existing scheme keeps its own name
    split = validate_nps_contribution_amounts(
        event_type="BUY",
        total=amount,
        employee_amount=employee_amount,
        employer_amount=employer_amount,
        voluntary_amount=voluntary_amount,
    )
    price = parse_nps_nav(price)
    validate_event_values("BUY", quantity, price, amount)
    instrument_id = find_or_create_nps_instrument(conn, details, name=name)
    account_id = find_or_create_nps_account(
        conn, pan=pan, pran=pran, tier=details.tier, now=now
    )
    detail: dict[str, object] = dict(split)
    detail["nps_contribution"] = True
    event_id = insert_manual_event(
        conn,
        account_id=account_id,
        instrument_id=instrument_id,
        event_type="BUY",
        trade_date=trade_date,
        quantity=quantity,
        price=price,
        amount=amount,
        fees=fees,
        now=now,
        detail=detail,
    )
    return {
        "event_id": event_id,
        "instrument_id": instrument_id,
        "account_id": account_id,
        "scheme_code": details.scheme_code,
        "tier": details.tier,
    }


def _source_lots(
    conn: sqlite3.Connection,
    *,
    account_id: int,
    instrument_id: int,
    pan: str,
    as_of: date,
) -> list[Any]:
    from chavanni.core.ledger.engine import load_ledger, replay_lots

    ledger = load_ledger(conn, as_of=as_of)
    rep = replay_lots(ledger, as_of=as_of)
    lots = [
        lot
        for lot in rep.open_lots
        if lot.account_id == account_id
        and lot.instrument_id == instrument_id
        and lot.remaining_units > Decimal("0")
        and (not lot.owner_pan or lot.owner_pan == pan)
    ]
    lots.sort(key=lambda lot: (lot.acq_date, lot.lot_id))
    return lots


def _slice_lots(lots: list[Any], units: Decimal) -> list[tuple[Any, Decimal, Decimal, Decimal]]:
    """(lot, units, cost, fees) slices for a move of `units`, conserving cost and fees exactly."""
    available = sum((lot.remaining_units for lot in lots), Decimal("0"))
    if units > available:
        raise NpsValidationError(
            f"Only {available.normalize():f} units are held in this scheme; can't move {units.normalize():f}."
        )
    remaining = units
    slices: list[tuple[Any, Decimal, Decimal, Decimal]] = []
    for lot in lots:
        if remaining <= Decimal("0"):
            break
        take = min(remaining, lot.remaining_units)
        if take <= Decimal("0"):
            continue
        if take == lot.remaining_units:
            cost = lot.remaining_cost
            fees = lot.remaining_fees
        else:
            # Same order of Decimal operations as the engine's FIFO disposal, so the source
            # lot's remaining cost plus this slice's moved cost add up to what was there before.
            ratio = take / lot.remaining_units
            cost = lot.remaining_cost * ratio
            fees = lot.remaining_fees * ratio
        slices.append((lot, take, cost, fees))
        remaining -= take
    if remaining > Decimal("0"):
        raise NpsValidationError("Not enough units in the selected scheme to move.")
    return slices


def record_nps_scheme_change(
    conn: sqlite3.Connection,
    *,
    pan: str,
    pran: str,
    from_instrument_id: int,
    trade_date: date,
    units: Decimal,
    to_scheme_code: str,
    to_pension_fund_manager: str,
    to_asset_class: str | None,
    to_tier: str,
    to_name: str | None,
    now: str,
) -> dict[str, object]:
    """Move units to another NPS scheme carrying cost and dates, never a taxable sale.

    Writes one TRANSFER_OUT on the source scheme and one TRANSFER_IN per source lot on the
    destination scheme. Both legs carry the same cost and fees to the paisa. The source and
    destination accounts are the PRAN's accounts for their tiers (a Tier II to Tier I move
    uses the PRAN's Tier I account). Must run inside the caller's write transaction.
    """
    from chavanni.core.ledger.mutations import insert_manual_event, validate_event_values

    clean_tier = normalize_nps_tier(to_tier)
    normalize_scheme_name(to_name)
    dest_details = parse_nps_metadata(
        scheme_code=to_scheme_code,
        pension_fund_manager=to_pension_fund_manager,
        asset_class=to_asset_class,
        tier=clean_tier,
    )
    if units <= Decimal("0"):
        raise NpsValidationError("The units to move must be greater than zero.")
    source_row = conn.execute(
        "SELECT id, kind, ticker, amc, metadata FROM instruments WHERE id = ?",
        (int(from_instrument_id),),
    ).fetchone()
    if source_row is None or str(source_row["kind"]) != NPS_KIND:
        raise NpsValidationError("Choose an NPS scheme to move units from.")
    source_details = nps_details_from_metadata(
        json.loads(source_row["metadata"] or "{}") if source_row["metadata"] else {},
        ticker=source_row["ticker"],
        amc=source_row["amc"],
    )
    if source_details is None:
        raise NpsValidationError("The source NPS scheme is missing its scheme code, manager or tier.")
    if source_details.tier == "I" and dest_details.tier == "II":
        raise NpsValidationError(
            "Only Tier II to Tier I moves and moves within a tier are allowed; Tier I can't move to Tier II."
        )
    clean_pan = str(pan).strip().upper()
    source_account = find_nps_account(conn, clean_pan, normalize_pran(pran), source_details.tier)
    if source_account is None:
        raise NpsValidationError("No NPS account is recorded for this PRAN and tier.")
    if source_account["owner_pan"] and str(source_account["owner_pan"]).upper() != clean_pan:
        raise NpsValidationError("That NPS account belongs to another PAN.")
    dest_instrument_id = find_or_create_nps_instrument(conn, dest_details, name=to_name)
    if dest_instrument_id == int(source_row["id"]):
        raise NpsValidationError("Choose a different scheme for the change.")
    dest_account_id = find_or_create_nps_account(
        conn, pan=pan, pran=pran, tier=dest_details.tier, now=now
    )
    lots = _source_lots(
        conn,
        account_id=int(source_account["id"]),
        instrument_id=int(source_row["id"]),
        pan=str(pan).upper(),
        as_of=trade_date,
    )
    slices = _slice_lots(lots, units)
    total_cost = sum((cost for _lot, _u, cost, _f in slices), Decimal("0"))
    total_fees = sum((fees for _lot, _u, _c, fees in slices), Decimal("0"))
    source_event_ids: set[int] = set()
    for lot, _take, _cost, _fees in slices:
        origin = getattr(lot, "origin_event_id", None)
        if origin is None:
            origin = getattr(lot, "lot_id", None)
        if origin is not None and int(origin) > 0:
            source_event_ids.add(int(origin))
    # A charge earlier in this scheme changes the units/cost available to this move; it is
    # protected while this change exists.
    protected_charge_ids: set[int] = set()
    for r in conn.execute(
        """
        SELECT le.id, le.detail FROM ledger_events le
        WHERE le.account_id = ? AND le.instrument_id = ? AND le.trade_date <= ?
          AND le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        """,
        (int(source_account["id"]), int(source_row["id"]), trade_date.isoformat()),
    ):
        try:
            d = json.loads(r["detail"] or "{}")
        except (TypeError, ValueError):
            d = {}
        if isinstance(d, dict) and d.get("nps_charge"):
            protected_charge_ids.add(int(r["id"]))
    change_id = uuid.uuid4().hex
    from chavanni.core.ledger.mutations import check_new_shortfalls, unmatched_units_by_key

    before_unmatched = unmatched_units_by_key(
        conn, [int(source_row["id"]), int(dest_instrument_id)]
    )
    out_price = (
        (total_cost / units).quantize(_PRICE_QUANTUM, rounding=ROUND_HALF_UP)
        if units > Decimal("0")
        else Decimal("0")
    )
    out_detail: dict[str, object] = {
        "nps_scheme_change": True,
        "change_id": change_id,
        "from_scheme_code": source_details.scheme_code,
        "to_scheme_code": dest_details.scheme_code,
        "to_instrument_id": dest_instrument_id,
        "to_tier": dest_details.tier,
        "source_event_ids": sorted(source_event_ids),
        "protected_charge_ids": sorted(protected_charge_ids),
    }
    validate_event_values("TRANSFER_OUT", units, out_price, total_cost)
    out_event_id = insert_manual_event(
        conn,
        account_id=int(source_account["id"]),
        instrument_id=int(source_row["id"]),
        event_type="TRANSFER_OUT",
        trade_date=trade_date,
        quantity=units,
        price=out_price,
        amount=total_cost,
        fees=total_fees,
        now=now,
        detail=out_detail,
    )
    in_event_ids: list[int] = []
    for index, (lot, take, cost, fees) in enumerate(slices):
        price = (
            ((cost + fees) / take).quantize(_PRICE_QUANTUM, rounding=ROUND_HALF_UP)
            if take > Decimal("0")
            else Decimal("0")
        )
        detail: dict[str, object] = {
            "nps_scheme_change": True,
            "change_id": change_id,
            "from_instrument_id": int(source_row["id"]),
            "from_scheme_code": source_details.scheme_code,
            "to_scheme_code": dest_details.scheme_code,
            "cost_known": bool(lot.cost_known),
            "acquired_known": bool(lot.acquired_known),
            "source_lot_index": index,
        }
        if lot.acquired_known:
            detail["original_acq_date"] = lot.acq_date.isoformat()
        in_event_ids.append(
            insert_manual_event(
                conn,
                account_id=dest_account_id,
                instrument_id=dest_instrument_id,
                event_type="TRANSFER_IN",
                trade_date=trade_date,
                quantity=take,
                price=price,
                amount=cost,
                fees=fees,
                now=now,
                detail=detail,
                dedup_extra=f"{change_id}:{index}",
            )
        )
    check_new_shortfalls(
        conn,
        [int(source_row["id"]), int(dest_instrument_id)],
        before_unmatched,
        verb="Recording this NPS scheme change",
        confirm_word="record",
    )
    return {
        "from_event_id": out_event_id,
        "to_event_ids": in_event_ids,
        "from_instrument_id": int(source_row["id"]),
        "to_instrument_id": dest_instrument_id,
        "account_id": dest_account_id,
        "units": str(units),
        "cost": str(total_cost),
        "fees": str(total_fees),
        "change_id": change_id,
    }


def record_nps_charge(
    conn: sqlite3.Connection,
    *,
    pan: str,
    pran: str,
    instrument_id: int,
    trade_date: date,
    units: Decimal,
    now: str,
) -> dict[str, object]:
    """Record an NPS charge that cancels units: units leave, with no taxable sale.

    Stored as a TRANSFER_OUT marked ``nps_charge``; gains ignore it and returns do not treat
    it as an unvalued transfer. Must run inside the caller's write transaction.
    """
    from chavanni.core.ledger.mutations import insert_manual_event, validate_event_values

    if units <= Decimal("0"):
        raise NpsValidationError("The units cancelled must be greater than zero.")
    row = conn.execute(
        "SELECT id, kind, ticker, amc, metadata FROM instruments WHERE id = ?",
        (int(instrument_id),),
    ).fetchone()
    if row is None or str(row["kind"]) != NPS_KIND:
        raise NpsValidationError("Choose an NPS scheme for the charge.")
    details = nps_details_from_metadata(
        json.loads(row["metadata"] or "{}") if row["metadata"] else {},
        ticker=row["ticker"],
        amc=row["amc"],
    )
    if details is None:
        raise NpsValidationError("The NPS scheme is missing its details.")
    clean_pan = str(pan).strip().upper()
    account = find_nps_account(conn, clean_pan, normalize_pran(pran), details.tier)
    if account is None:
        raise NpsValidationError("No NPS account is recorded for this PRAN and tier.")
    if account["owner_pan"] and str(account["owner_pan"]).upper() != clean_pan:
        raise NpsValidationError("That NPS account belongs to another PAN.")
    lots = _source_lots(
        conn,
        account_id=int(account["id"]),
        instrument_id=int(row["id"]),
        pan=str(pan).upper(),
        as_of=trade_date,
    )
    available = sum((lot.remaining_units for lot in lots), Decimal("0"))
    if units > available:
        raise NpsValidationError(
            f"Only {available.normalize():f} units are held in this scheme; can't cancel {units.normalize():f}."
        )
    validate_event_values("TRANSFER_OUT", units, Decimal("0"), Decimal("0"))
    from chavanni.core.ledger.mutations import check_new_shortfalls, unmatched_units_by_key

    before_unmatched = unmatched_units_by_key(conn, [int(row["id"])])
    detail = {
        "nps_charge": True,
        "scheme_code": details.scheme_code,
        "tier": details.tier,
    }
    event_id = insert_manual_event(
        conn,
        account_id=int(account["id"]),
        instrument_id=int(row["id"]),
        event_type="TRANSFER_OUT",
        trade_date=trade_date,
        quantity=units,
        price=Decimal("0"),
        amount=Decimal("0"),
        fees=Decimal("0"),
        now=now,
        detail=detail,
    )
    check_new_shortfalls(
        conn,
        [int(row["id"])],
        before_unmatched,
        verb="Recording this NPS charge",
        confirm_word="record",
    )
    return {
        "event_id": event_id,
        "instrument_id": int(row["id"]),
        "account_id": int(account["id"]),
    }


def set_nps_nav(
    conn: sqlite3.Connection,
    *,
    instrument_id: int,
    as_of: date,
    nav: Decimal,
) -> None:
    """Store a hand-entered NAV for an NPS scheme (source ``manual``)."""
    row = conn.execute(
        "SELECT id, kind FROM instruments WHERE id = ?", (int(instrument_id),)
    ).fetchone()
    if row is None or str(row["kind"]) != NPS_KIND:
        raise NpsValidationError("NAV entry applies only to an NPS scheme.")
    nav = parse_nps_nav(nav)
    if as_of > today_ist():
        raise NpsValidationError("The NAV date can't be after today.")
    with write_tx(conn):
        conn.execute(
            """
            INSERT INTO prices (instrument_id, as_of, source, price, currency)
            VALUES (?, ?, 'manual', ?, 'INR')
            ON CONFLICT(instrument_id, as_of, source) DO UPDATE SET price = excluded.price
            """,
            (int(instrument_id), as_of.isoformat(), format(nav, "f")),
        )


def is_nps_internal_move(detail: Mapping[str, object] | None) -> bool:
    """A scheme change or unit-cancelling charge inside NPS: no external cashflow, not a sale."""
    return bool(detail) and bool(detail.get("nps_scheme_change") or detail.get("nps_charge"))


def is_nps_charge(detail: Mapping[str, object] | None) -> bool:
    return bool(detail) and bool(detail.get("nps_charge"))


def nps_change_id(detail: Mapping[str, object] | None) -> str:
    """The change_id of a scheme-change row, or '' for any other row."""
    if not detail or not detail.get("nps_scheme_change"):
        return ""
    raw = detail.get("change_id")
    return str(raw).strip() if raw is not None else ""


def scheme_change_dependency_ids(detail: Mapping[str, object] | None) -> set[int]:
    """Earlier event ids a scheme-change out leg drew units from or depends on."""
    if not detail:
        return set()
    out: set[int] = set()
    for key in ("source_event_ids", "protected_charge_ids"):
        raw = detail.get(key)
        if isinstance(raw, (list, tuple)):
            for value in raw:
                try:
                    out.add(int(value))
                except (TypeError, ValueError):
                    continue
    return out


def validate_nps_scheme_change_events(rows: list[Mapping[str, object]]) -> None:
    """Refuse NPS rows that are not complete, consistent scheme changes.

    Used by imports/commits after conflict answers: a file, conflict answer or archive can never
    bring in half a scheme change. `rows` are active (non-REVERSAL) event mappings with
    event_type, quantity, amount, fees, trade_date, detail (dict or JSON text) and optionally
    kind, id, account_id, instrument_id.
    """
    groups: dict[str, list[Mapping[str, object]]] = {}
    for row in rows:
        ev_type = str(row.get("event_type") or "").upper()
        if ev_type == "REVERSAL":
            continue
        raw_detail = row.get("detail")
        if isinstance(raw_detail, Mapping):
            detail = dict(raw_detail)
        else:
            try:
                parsed = json.loads(str(raw_detail or "{}"))
            except (TypeError, ValueError):
                parsed = {}
            detail = parsed if isinstance(parsed, dict) else {}
        kind = str(row.get("kind") or "").lower()
        if kind == "nps":
            if ev_type in ("DIVIDEND", "DIVIDEND_REINVEST", "INTEREST"):
                raise ValueError(f"{ev_type} is not supported for NPS; NPS tax isn't supported yet.")
            if ev_type == "BUY":
                if row.get("price") in (None, ""):
                    raise ValueError("An NPS contribution needs a NAV.")
                try:
                    parse_nps_nav(row.get("price"))
                except NpsValidationError as exc:
                    raise ValueError(str(exc)) from exc
                try:
                    validate_nps_contribution_amounts(
                        event_type="BUY",
                        total=Decimal(str(row.get("amount") or "0")),
                        employee_amount=detail.get("employee_amount"),
                        employer_amount=detail.get("employer_amount"),
                        voluntary_amount=detail.get("voluntary_amount"),
                    )
                except NpsValidationError as exc:
                    raise ValueError(str(exc)) from exc
            if detail.get("nps_scheme_change") and ev_type not in ("TRANSFER_IN", "TRANSFER_OUT"):
                raise ValueError("nps_scheme_change applies only to TRANSFER_IN or TRANSFER_OUT.")
            if detail.get("nps_charge") and ev_type != "TRANSFER_OUT":
                raise ValueError("nps_charge applies only to a TRANSFER_OUT.")
        if ev_type not in ("TRANSFER_IN", "TRANSFER_OUT"):
            continue
        if detail.get("nps_charge"):
            continue
        if not detail.get("nps_scheme_change"):
            raise ValueError(
                "An NPS TRANSFER_OUT/TRANSFER_IN must be part of a complete scheme change. "
                "Enter it from Holdings -> NPS -> Scheme change (or export/import the full ledger archive)."
            )
        cid = str(detail.get("change_id") or "").strip()
        if not cid:
            raise ValueError(
                "An NPS scheme change row is missing its change_id. Enter it from Holdings -> NPS -> "
                "Scheme change or import the full ledger archive."
            )
        groups.setdefault(cid, []).append(row)

    def _dec(value: object) -> Decimal:
        try:
            return Decimal(str(value or "0"))
        except InvalidOperation as exc:
            raise ValueError("An NPS scheme change row has an invalid number.") from exc

    for cid, group in groups.items():
        outs = [r for r in group if str(r.get("event_type")).upper() == "TRANSFER_OUT"]
        ins = [r for r in group if str(r.get("event_type")).upper() == "TRANSFER_IN"]
        label = f"'{cid[:12]}'"
        if len(outs) != 1 or not ins:
            raise ValueError(
                f"NPS scheme change {label} must have one TRANSFER_OUT and at least one TRANSFER_IN; "
                "a half change is refused."
            )
        out = outs[0]
        dates = {str(r.get("trade_date") or "") for r in group}
        if len(dates) != 1:
            raise ValueError(f"All legs of NPS scheme change {label} must be on the same date.")
        if sum((_dec(r.get("quantity")) for r in ins), Decimal("0")) != _dec(out.get("quantity")):
            raise ValueError(
                f"NPS scheme change {label}: TRANSFER_IN units must add up to the TRANSFER_OUT units."
            )
        if sum((_dec(r.get("amount")) for r in ins), Decimal("0")) != _dec(out.get("amount")):
            raise ValueError(
                f"NPS scheme change {label}: TRANSFER_IN amounts must add up to the TRANSFER_OUT amount."
            )
        if sum((_dec(r.get("fees")) for r in ins), Decimal("0")) != _dec(out.get("fees")):
            raise ValueError(
                f"NPS scheme change {label}: TRANSFER_IN fees must add up to the TRANSFER_OUT fees."
            )
        if all(r.get("instrument_id") is not None for r in group):
            out_iid = int(out.get("instrument_id"))  # type: ignore[arg-type]
            if any(int(r.get("instrument_id")) == out_iid for r in ins):  # type: ignore[arg-type]
                raise ValueError(
                    f"NPS scheme change {label} must move units to a different scheme."
                )
        out_tier = str(out.get("tier") or "").upper()
        in_tiers = {str(r.get("tier") or "").upper() for r in ins}
        if out_tier == "I" and "II" in in_tiers:
            raise ValueError(
                f"NPS scheme change {label}: Tier I can't move to Tier II; only Tier II to Tier I "
                "and moves within a tier are allowed."
            )
        if all(r.get("account_id") is not None for r in group):
            owners = {str(r.get("owner_pan") or "").upper() for r in group}
            if "" in owners or len(owners) > 1:
                raise ValueError(
                    f"All legs of NPS scheme change {label} must belong to the same PAN."
                )
