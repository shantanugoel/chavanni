"""An independent, small tax calculator for tests (issue #28).

It deliberately imports nothing from `chavanni`: the rules below are written again from
`docs/tax-rules.md`.  It accepts the same made-up inputs as the worked examples and returns rows and
totals in the same shape, so the tests can compare it with the agreed answers and with the app.

It covers FIFO per account, same-day speculative matching, splits, bonus shares (including bonus
stripping), own-account transfers, mergers and demergers, holding periods, sections, rates, the
31-Jan-2018 value, the annual exemption and capital-loss set-off, plus the simple SGB, EPF and
dividend rules used by the examples.
"""

from __future__ import annotations

import calendar
import re
from collections import defaultdict, deque
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_FLOOR, ROUND_HALF_UP, Decimal, localcontext

ZERO = Decimal("0")
ONE = Decimal("1")
HUNDRED = Decimal("100")
PAISA = Decimal("0.01")
_UNIT_PART = Decimal("1E-18")
_DEMAT_NUMBER_RE = re.compile(r"^(?:\d{16}|IN\d{14})$")
BUDGET_2024 = date(2024, 7, 23)
SECTION_50AA = date(2023, 4, 1)
NEW_SPECIFIED_DEFINITION = date(2025, 4, 1)
GRANDFATHER_CUTOFF = date(2018, 1, 31)
SGB_2026 = date(2026, 4, 1)
EPF_2021 = date(2021, 4, 1)
EPF_LIMIT = Decimal("250000")
EPF_LIMIT_NO_EMPLOYER = Decimal("500000")


def money(value: Decimal) -> Decimal:
    # Drop the last-digit noise, then round an exact half paisa up (away from zero for negatives),
    # as the format and the app's to_paisa() say.
    with localcontext() as ctx:
        ctx.prec = 60
        return value.quantize(Decimal("1E-12"), rounding=ROUND_HALF_UP).quantize(
            PAISA, rounding=ROUND_HALF_UP
        )


def money_text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    return f"{money(value):.2f}"


def unit_text(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def rate_text(value: Decimal | None) -> str | None:
    if value is None:
        return None
    raw = format(value.normalize(), "f")
    return "0" if raw in ("", "-0") else raw


def add_months(value: date, months: int) -> date:
    total = value.year * 12 + value.month - 1 + months
    year, month_index = divmod(total, 12)
    month = month_index + 1
    return date(year, month, min(value.day, calendar.monthrange(year, month)[1]))


def indian_fy(value: date) -> str:
    start = value.year if value.month >= 4 else value.year - 1
    return f"{start}-{(start + 1) % 100:02d}"


def fy_bounds(fy: str) -> tuple[date, date]:
    start = int(fy.split("-")[0])
    return date(start, 4, 1), date(start + 1, 3, 31)


def parse_fys(spec: str) -> list[str]:
    if " to " in spec:
        return [part.strip() for part in spec.split(" to ")]
    return [spec.strip()]


def _row_cmp_date(a: dict, b: dict) -> tuple[object, ...]:
    return (a.get("sale") or "", unit_text(Decimal(str(a.get("units", 0)))))


@dataclass
class Lot:
    account: str
    instrument: str
    units: Decimal
    cost: Decimal  # total remaining cost including purchase fees
    acq_date: date
    queue_date: date
    bought_by: str | None
    fees: Decimal = ZERO  # purchase-fees component inside `cost`
    acquired_known: bool = True
    cost_known: bool = True
    event_type: str = "BUY"
    split_date: date | None = None
    bonus_action_id: str | None = None
    bonus_adjustment: Decimal = ZERO
    bonus_record_date: date | None = None
    bonus_ex_date: date | None = None
    unverified_transfer: bool = False
    bonus_affected: bool = False
    sgb_primary: bool = False
    original_units: Decimal | None = None
    fmv_per_unit: Decimal | None = None
    fmv_carried: bool = False
    fmv_unverified: bool = False


def _share_out_units(eligible: list[Lot], credited: Decimal) -> list[Decimal]:
    """Allocate `credited` units proportionally in FIFO order; last lot takes rounding remainder."""
    with localcontext() as ctx:
        ctx.prec = 60
        total_old = sum((lot.units for lot in eligible), ZERO)
        left = credited
        out: list[Decimal] = []
        for lot in eligible[:-1]:
            part = (credited * lot.units / total_old).quantize(_UNIT_PART, rounding=ROUND_FLOOR)
            out.append(part)
            left -= part
        out.append(left)
    return out


@dataclass
class BonusAction:
    source_id: str
    instrument: str
    ex_date: date
    record_date: date | None
    allotment_date: date | None
    num: Decimal
    den: Decimal
    pending: dict[str, Decimal] = field(default_factory=dict)


@dataclass
class Calculator:
    inputs: dict
    fys: list[str]
    accounts: dict[str, str] = field(default_factory=dict)
    account_objs: dict[str, dict] = field(default_factory=dict)
    instruments: dict[str, dict] = field(default_factory=dict)
    lots: dict[tuple[str, str], deque[Lot]] = field(default_factory=lambda: defaultdict(deque))
    rows: list[dict] = field(default_factory=list)
    synthetic_sale_dates: dict[str, date] = field(default_factory=dict)
    completed_rows: list[dict] = field(default_factory=list)
    speculative_rows: list[dict] = field(default_factory=list)
    transfer_pairs_out: dict[str, str] = field(default_factory=dict)
    carried_slices: dict[str, list[dict]] = field(default_factory=dict)
    actions: list[dict] = field(default_factory=list)
    bonus_actions: dict[str, BonusAction] = field(default_factory=dict)
    pending_credits: dict[date, list[tuple[BonusAction, str, Decimal]]] = field(default_factory=lambda: defaultdict(list))
    action_to_source: dict[str, str] = field(default_factory=dict)
    source_to_action: dict[str, str] = field(default_factory=dict)
    speculative_seen: set[tuple[str, str]] = field(default_factory=set)
    today_rows: list[dict] = field(default_factory=list)
    # Units already marked in doubt, by (undated source lot, purchase lot) (issue #28 review B).
    undated_marked: dict[tuple[int, int], Decimal] = field(default_factory=dict)

    def __post_init__(self) -> None:
        for account in self.inputs.get("accounts", []):
            aid = str(account["id"])
            self.accounts[aid] = str(account["pan"]).upper()
            self.account_objs[aid] = account
        for inst in self.inputs.get("instruments", []):
            self.instruments[str(inst["id"])] = inst
        if any(tx.get("instrument") is None for tx in self.inputs.get("transactions", [])):
            self.instruments[None] = {  # type: ignore[index]
                "id": "__epf__",
                "kind": "epf",
                "name": "Provident fund",
                "facts": {},
            }
        self.actions = list(self.inputs.get("corporate_actions", []))
        for ca in self.actions:
            self.action_to_source[str(ca["id"])] = str(ca["id"])
        self._match_transfers()

    # ----------------------------------------------------------------------------------------
    # Instrument facts and dates
    # ----------------------------------------------------------------------------------------

    def kind_of(self, inst_key: object) -> str:
        inst = self.instruments.get(inst_key) or {}
        raw = str(inst.get("kind", "equity")).lower()
        isin = str(inst.get("isin") or "").strip().upper()
        if raw == "equity" and isin.startswith("INF"):
            return "etf"
        return {"gold_bond": "sgb"}.get(raw, raw)

    def facts_of(self, inst_key: object) -> dict:
        return (self.instruments.get(inst_key) or {}).get("facts") or {}

    def _account_in_demat(self, account: str) -> bool:
        acc = self.account_objs.get(account)
        if not acc:
            return False
        if str(acc.get("kind", "")).lower() not in ("demat", "broker"):
            return False
        number = re.sub(r"[\s-]+", "", str(acc.get("number") or "").upper())
        return bool(_DEMAT_NUMBER_RE.match(number))

    def scheme_basis(self, inst_key: object, on_date: date) -> str:
        kind = self.kind_of(inst_key)
        if kind == "equity":
            return "equity_oriented"
        if kind not in ("mutual_fund", "etf"):
            return "other"
        facts = self.facts_of(inst_key)
        if facts.get("fund_class"):
            return str(facts["fund_class"])
        category = str(facts.get("amfi_category") or "")
        name = str((self.instruments.get(inst_key) or {}).get("name") or "")
        old = on_date < NEW_SPECIFIED_DEFINITION
        if "Equity Scheme" in category or "Aggressive Hybrid" in category:
            return "equity_oriented"
        if "Debt Scheme" in category:
            return "specified_mf"
        if "Gold ETF" in category:
            return "specified_mf" if old else "other"
        if "FoF Domestic" in category:
            if "gold" in name.lower():
                return "specified_mf" if old else "other"
            if "equity" in name.lower():
                return "specified_mf" if old else "equity_oriented"
            return "other"
        if "FoF Overseas" in category or "ETF" in category:
            return "specified_mf" if old else "other"
        if kind in ("mutual_fund", "etf") and not facts.get("fund_class") and not category:
            return "specified_mf"
        if kind == "mutual_fund":
            return "other"
        return "other"

    def _match_transfers(self) -> None:
        txs = self.inputs.get("transactions", [])
        outs = [t for t in txs if str(t["type"]).upper() == "TRANSFER_OUT"]
        ins = [t for t in txs if str(t["type"]).upper() == "TRANSFER_IN"]
        candidates: dict[str, list[str]] = defaultdict(list)
        reverse: dict[str, list[str]] = defaultdict(list)
        by_id = {str(t["id"]): t for t in txs}
        for out in outs:
            for inn in ins:
                if out.get("instrument") != inn.get("instrument") or out.get("account") == inn.get("account"):
                    continue
                if self.accounts.get(str(out["account"])) != self.accounts.get(str(inn["account"])):
                    continue
                if Decimal(str(out["units"])) != Decimal(str(inn["units"])):
                    continue
                d_out = date.fromisoformat(str(out["date"]))
                d_in = date.fromisoformat(str(inn["date"]))
                if not (d_out <= d_in and (d_in - d_out).days <= 3):
                    continue
                if any(
                    ca.get("instrument") == out.get("instrument")
                    and ca.get("kind") in ("SPLIT", "BONUS", "DEMERGER")
                    and d_out < date.fromisoformat(str(ca["ex_date"])) <= d_in
                    for ca in self.actions
                ):
                    continue
                candidates[str(out["id"])].append(str(inn["id"]))
                reverse[str(inn["id"])].append(str(out["id"]))
        for out_id, cands in candidates.items():
            if len(cands) != 1:
                continue
            in_id = cands[0]
            if len(reverse[in_id]) == 1 and reverse[in_id][0] == out_id:
                self.transfer_pairs_out[out_id] = in_id
        _ = by_id

    # ----------------------------------------------------------------------------------------
    # Lots
    # ----------------------------------------------------------------------------------------

    def _append_lot(self, lot: Lot) -> None:
        if lot.original_units is None:
            lot.original_units = lot.units
        queue = self.lots[(lot.account, lot.instrument)]
        # queue_date, then stable acquisition order; existing lots keep their order.
        queue.append(lot)

    def _ordered_lots(self, account: str, instrument: str) -> list[Lot]:
        return sorted(
            list(self.lots[(account, instrument)]),
            key=lambda lot: (lot.queue_date, lot.acq_date, lot.bought_by or ""),
        )

    def _remove_lot(self, account: str, instrument: str, lot: Lot) -> None:
        queue = self.lots[(account, instrument)]
        if lot in queue:
            queue.remove(lot)

    def _new_purchase_lot(
        self, tx: dict, *, account: str, instrument: str, units: Decimal, amount: Decimal,
        fees: Decimal, lot_date: date, acquired_known: bool, cost_known: bool,
        acq_date: date | None, bought_by: str,
    ) -> Lot:
        lot = Lot(
            account=account,
            instrument=instrument,
            units=units,
            cost=amount + fees if cost_known else ZERO,
            fees=fees if cost_known else ZERO,
            acq_date=acq_date or lot_date,
            queue_date=acq_date or lot_date,
            bought_by=bought_by,
            acquired_known=acquired_known,
            cost_known=cost_known,
            event_type=str(tx.get("type", "BUY")),
            sgb_primary=str(tx.get("type")) == "SGB_ISSUE",
        )
        self._append_lot(lot)
        return lot

    # ----------------------------------------------------------------------------------------
    # Classification
    # ----------------------------------------------------------------------------------------

    def _classify(
        self,
        *,
        instrument: str,
        account: str,
        lot: Lot,
        acq_date: date | None,
        acquired_known: bool,
        sell_date: date,
        sell_event_type: str,
        lot_event_type: str,
        split_date: date | None,
        actual_cost: Decimal,
        sale_gross: Decimal,
        sale_fees: Decimal,
        tx: dict,
    ) -> dict:
        kind = self.kind_of(instrument)
        facts = self.facts_of(instrument)
        is_gain = (sale_gross - sale_fees - actual_cost) > ZERO
        if kind == "sgb":
            details_issue = facts.get("sgb_issue_date")
            details_maturity = facts.get("sgb_maturity_date")
            series = facts.get("sgb_series")
            listed = (
                sell_event_type == "SELL"
                or lot_event_type == "BUY"
                or self._account_in_demat(account)
            )
            if sell_event_type == "REDEMPTION":
                if sell_date >= SGB_2026:
                    # Fixtures testing SGBs must state explicit sgb_issue_date / sgb_maturity_date;
                    # the oracle intentionally does not embed RBI's tranche lookup table.
                    issue_on = date.fromisoformat(str(details_issue)) if details_issue else None
                    maturity_on = (
                        date.fromisoformat(str(details_maturity)) if details_maturity else None
                    )
                    original_subscriber = lot_event_type == "SGB_ISSUE" or lot.sgb_primary
                    base_ev = "Unverified" if lot.unverified_transfer else "Verified"
                    if original_subscriber and (issue_on is None or maturity_on is None):
                        return {
                            "term": "UNKNOWN",
                            "section": None,
                            "rate": None,
                            "hold_from": acq_date or lot.acq_date,
                            "evidence": base_ev,
                            "incomplete": True,
                        }
                    if (
                        original_subscriber
                        and issue_on is not None
                        and maturity_on is not None
                        and sell_date >= maturity_on
                        and issue_on - timedelta(days=30)
                        <= (acq_date or lot.acq_date)
                        <= issue_on + timedelta(days=7)
                    ):
                        return self._decision(
                            "EXEMPT", "EXEMPT", Decimal("0"), acq_date or lot.acq_date, base_ev
                        )
                    if not listed:
                        return self._decision(
                            "STCG", "SLAB", None, acq_date or lot.acq_date, "Unverified"
                        )
                    anniv = add_months(acq_date or lot.acq_date, 12)
                    if sell_date > anniv:
                        return self._decision(
                            "LTCG", "112", Decimal("12.5"), acq_date or lot.acq_date, "Unverified"
                        )
                    return self._decision(
                        "STCG", "SLAB", None, acq_date or lot.acq_date, "Unverified"
                    )
                # Before 1 April 2026: only series 2015-I is the 2015 Scheme.
                if series == "2015-I":
                    return self._decision(
                        "EXEMPT", "EXEMPT", Decimal("0"), acq_date or lot.acq_date, "Verified"
                    )
                if not listed and sell_date >= BUDGET_2024:
                    return self._decision(
                        "STCG", "SLAB", None, acq_date or lot.acq_date, "Unverified"
                    )
                months = 12 if listed else 36
                if sell_date > add_months(acq_date or lot.acq_date, months):
                    rate = Decimal("10") if listed else Decimal("20")
                    if sell_date >= BUDGET_2024:
                        rate = Decimal("12.5")
                    return self._decision(
                        "LTCG", "112", rate, acq_date or lot.acq_date, "Unverified"
                    )
                return self._decision(
                    "STCG", "SLAB", None, acq_date or lot.acq_date, "Unverified"
                )
            # Sale on the exchange is always taxable.
            listed = True
            months = 12
            anniv = add_months(acq_date or lot.acq_date, months)
            if sell_date > anniv:
                rate = Decimal("12.5") if sell_date >= BUDGET_2024 else Decimal("10")
                return self._decision(
                    "LTCG", "112", rate, acq_date or lot.acq_date, "Unverified"
                )
            return self._decision(
                "STCG", "SLAB", None, acq_date or lot.acq_date, "Unverified"
            )

        basis = self.scheme_basis(instrument, sell_date)
        unclassified_fund = (
            kind in ("mutual_fund", "etf")
            and not facts.get("fund_class")
            and not facts.get("amfi_category")
        )
        hold_from = acq_date or lot.acq_date
        evidence = "Verified"
        if unclassified_fund:
            evidence = "Unverified"
        if split_date is not None:
            hold_from = max(hold_from, split_date) if is_gain else hold_from
            evidence = "Unverified"
        if lot.unverified_transfer or lot.fmv_unverified:
            evidence = "Unverified"
        if (account, instrument) in self.speculative_seen:
            evidence = "Unverified"
        if unclassified_fund and not is_gain and sell_date > add_months(hold_from, 12):
            rate = Decimal("12.5") if sell_date >= BUDGET_2024 else Decimal("20")
            dec = self._decision("LTCG", "112", rate, hold_from, "Unverified")
            if date(2017, 4, 1) <= sell_date <= date(2018, 3, 31):
                dec["loss_not_set_off"] = True
            return dec
        if basis == "specified_mf" and (acq_date or lot.acq_date) >= SECTION_50AA:
            return self._decision("STCG", "SLAB", None, hold_from, evidence)
        listed = kind in ("equity", "etf")
        if basis == "equity_oriented":
            months = 12
        elif listed:
            if sell_date >= BUDGET_2024:
                months = 12
                if basis != "equity_oriented":
                    over12 = sell_date > add_months(hold_from, 12)
                    over24 = sell_date > add_months(hold_from, 24)
                    if over12 and not over24 and evidence == "Verified":
                        evidence = "Supported"
            else:
                months = 36 if basis != "equity_oriented" else 12
        else:
            months = 24 if sell_date >= BUDGET_2024 else 36
        long_term = sell_date > add_months(hold_from, months)
        if basis == "equity_oriented":
            if long_term:
                if sell_date <= date(2018, 3, 31):
                    ev = evidence
                    if (sale_gross - sale_fees - actual_cost) < ZERO and ev == "Verified":
                        ev = "Supported"
                    return self._decision("EXEMPT", "10(38)", Decimal("0"), hold_from, ev)
                rate = Decimal("12.5") if sell_date >= BUDGET_2024 else Decimal("10")
                return self._decision("LTCG", "112A", rate, hold_from, evidence)
            rate = Decimal("20") if sell_date >= BUDGET_2024 else Decimal("15")
            return self._decision("STCG", "111A", rate, hold_from, evidence)
        if long_term:
            rate = Decimal("12.5") if sell_date >= BUDGET_2024 else Decimal("20")
            return self._decision("LTCG", "112", rate, hold_from, evidence)
        return self._decision("STCG", "SLAB", None, hold_from, evidence)

    @staticmethod
    def _decision(term: str, section: str, rate: Decimal | None, hold_from: date, evidence: str) -> dict:
        return {"term": term, "section": section, "rate": rate, "hold_from": hold_from, "evidence": evidence}

    # ----------------------------------------------------------------------------------------
    # Disposals
    # ----------------------------------------------------------------------------------------

    def _dispose(
        self,
        *,
        tx: dict,
        account: str,
        instrument: str,
        units: Decimal,
        sale_amount: Decimal,
        fees: Decimal,
        stt: Decimal,
        explicit_sell_event: str | None = None,
    ) -> None:
        sell_date = date.fromisoformat(str(tx["date"]))
        sell_event_type = explicit_sell_event or {
            "SELL": "SELL",
            "REDEMPTION": "REDEMPTION",
            "SGB_MATURITY": "REDEMPTION",
            "SGB_PREMATURE": "REDEMPTION",
        }.get(str(tx["type"]).upper(), "SELL")
        remaining_units = units
        sale_rem = sale_amount
        fee_rem = fees
        stt_rem = stt
        total_units = units
        row_start = len(self.rows)
        completed_start = len(self.completed_rows)
        while remaining_units > ZERO:
            lots = self._ordered_lots(account, instrument)
            if not lots:
                break
            lot = lots[0]
            take = min(remaining_units, lot.units)
            if take == remaining_units:
                slice_gross = sale_rem
                slice_fee = fee_rem
                slice_stt = stt_rem
            else:
                frac = take / remaining_units
                slice_gross = min(sale_rem, max(ZERO, money(sale_rem * frac)))
                slice_fee = min(fee_rem, max(ZERO, money(fee_rem * frac)))
                slice_stt = min(stt_rem, max(ZERO, money(stt_rem * frac)))
                sale_rem -= slice_gross
                fee_rem -= slice_fee
                stt_rem -= slice_stt
            if take == lot.units:
                slice_cost = lot.cost
                slice_adj = lot.bonus_adjustment
                lot.cost = ZERO
                lot.fees = ZERO
                lot.units = ZERO
                lot.bonus_adjustment = ZERO
                self._remove_lot(account, instrument, lot)
            else:
                frac = take / lot.units
                slice_cost = min(lot.cost, max(ZERO, money(lot.cost * frac)))
                slice_fees = min(lot.fees, slice_cost, max(ZERO, money(lot.fees * frac)))
                slice_adj = min(lot.bonus_adjustment, max(ZERO, money(lot.bonus_adjustment * frac)))
                lot.cost -= slice_cost
                lot.fees -= slice_fees
                lot.units -= take
                lot.bonus_adjustment -= slice_adj
            acquisition_date = lot.acq_date if lot.acquired_known else None
            if not (lot.acquired_known and lot.cost_known):
                # A known purchase date keeps the term, section and rate it would have had:
                # only the cost and gain are unknown (issue #28 correction).
                decision = None
                if lot.acquired_known and lot.split_date is None:
                    decision = self._classify(
                        instrument=instrument,
                        account=account,
                        lot=lot,
                        acq_date=lot.acq_date,
                        acquired_known=True,
                        sell_date=sell_date,
                        sell_event_type=sell_event_type,
                        lot_event_type=lot.event_type,
                        split_date=lot.split_date,
                        actual_cost=ZERO,
                        sale_gross=slice_gross,
                        sale_fees=slice_fee,
                        tx=tx,
                    )
                row = self._incomplete_row(
                    tx=tx,
                    units=take,
                    sale_amount=slice_gross - slice_fee,
                    acquisition_date=acquisition_date,
                    bought_by=lot.bought_by if lot.acquired_known else None,
                    evidence=decision["evidence"] if decision else "Unverified",
                    decision=decision,
                )
                self._add_row(row)
            else:
                actual_cost = slice_cost
                decision = self._classify(
                    instrument=instrument,
                    account=account,
                    lot=lot,
                    acq_date=lot.acq_date,
                    acquired_known=lot.acquired_known,
                    sell_date=sell_date,
                    sell_event_type=sell_event_type,
                    lot_event_type=lot.event_type,
                    split_date=lot.split_date,
                    actual_cost=actual_cost,
                    sale_gross=slice_gross,
                    sale_fees=slice_fee,
                    tx=tx,
                )
                if decision.get("incomplete"):
                    row = {
                        "sale": str(tx["id"]),
                        "units": unit_text(take),
                        "acquired": lot.acq_date.isoformat(),
                        "bought_by": lot.bought_by,
                        "term": "UNKNOWN",
                        "section": None,
                        "sale_amount": money_text(money(slice_gross) - money(slice_fee)),
                        "cost": money_text(actual_cost),
                        "gain": None,
                        "rate_percent": None,
                        "evidence": decision["evidence"],
                    }
                    self._add_row(row)
                    remaining_units -= take
                    continue
                cost_of_acq = actual_cost
                if (
                    decision["section"] == "112A"
                    and (lot.acq_date < date(2018, 2, 1))
                    and not (lot.split_date is not None and lot.split_date > GRANDFATHER_CUTOFF)
                ):
                    if lot.fmv_carried:
                        fmv = lot.fmv_per_unit
                    else:
                        raw_fmv = self.facts_of(instrument).get("fmv_31_jan_2018")
                        fmv = Decimal(str(raw_fmv)) if raw_fmv is not None else None
                    if fmv is not None:
                        fmv_total = fmv * take
                        deemed = max(actual_cost, min(fmv_total, slice_gross))
                        cost_of_acq = deemed
                sale_q = money(slice_gross)
                fee_q = money(slice_fee)
                cost_q = money(cost_of_acq)
                gain_q = sale_q - fee_q - cost_q
                row = {
                    "sale": str(tx["id"]),
                    "units": unit_text(take),
                    "acquired": lot.acq_date.isoformat(),
                    "bought_by": lot.bought_by,
                    "term": decision["term"],
                    "section": decision["section"],
                    "sale_amount": money_text(sale_q - fee_q),
                    "cost": money_text(cost_q),
                    "gain": money_text(gain_q),
                    "rate_percent": rate_text(decision["rate"]),
                    "evidence": decision["evidence"],
                }
                if decision["hold_from"] != lot.acq_date:
                    row["held_from"] = decision["hold_from"].isoformat()
                if slice_adj > ZERO:
                    row["cost_adjustment"] = money_text(slice_adj)
                    row["evidence"] = "Unverified"
                if lot.bonus_affected:
                    row["evidence"] = "Unverified"
                self._add_row(row)
                self.completed_rows.append(
                    {
                        "pan": self.accounts[account],
                        "fy": indian_fy(sell_date),
                        "section": decision["section"],
                        "rate": decision["rate"],
                        "term": decision["term"],
                        "gain": gain_q,
                        "loss_not_set_off": bool(decision.get("loss_not_set_off", False)),
                        "row": row,
                        "lot": lot,
                        "sell_date": sell_date,
                        "account": account,
                        "instrument": instrument,
                        "units": take,
                        "_loss_ignored": ZERO,
                    }
                )
            remaining_units -= take
        self._apply_unknown_order(
            account=account,
            instrument=instrument,
            tx=tx,
            row_start=row_start,
            completed_start=completed_start,
        )
        if remaining_units > ZERO:
            row = self._incomplete_row(
                tx=tx,
                units=remaining_units,
                sale_amount=(sale_rem - fee_rem)
                if remaining_units != total_units
                else (sale_amount - fees),
                acquisition_date=None,
                bought_by=None,
                evidence="Unverified",
            )
            self._add_row(row)

    def _incomplete_row(
        self, *, tx: dict, units: Decimal, sale_amount: Decimal, acquisition_date: date | None,
        bought_by: str | None, evidence: str | None, decision: dict | None = None,
    ) -> dict:
        return {
            "sale": str(tx["id"]),
            "units": unit_text(units),
            "acquired": acquisition_date.isoformat() if acquisition_date else None,
            "bought_by": bought_by,
            "term": decision["term"] if decision else "UNKNOWN",
            "section": decision["section"] if decision else None,
            "sale_amount": money_text(sale_amount),
            "cost": None,
            "gain": None,
            "rate_percent": rate_text(decision["rate"]) if decision else None,
            "evidence": evidence,
        }

    def _add_row(self, row: dict) -> None:
        self.rows.append(row)
        self.today_rows.append(row)

    def _apply_unknown_order(
        self,
        *,
        account: str,
        instrument: str,
        tx: dict,
        row_start: int,
        completed_start: int,
    ) -> None:
        """Mark what undated units still held could have filled, youngest purchase first.

        The app caps the in-doubt units of any one purchase at the undated units' own count over
        all its sales (docs/tax-rules.md, decision 4), so repeated sales cannot mark more units
        of one purchase than the undated units that could have replaced them.
        """
        if len(self.completed_rows) <= completed_start:
            return
        undated_lots = [
            lot
            for lot in self.lots[(account, instrument)]
            if not lot.acquired_known and lot.units > ZERO
        ]
        if not undated_lots:
            return
        completed = list(self.completed_rows[completed_start:])
        allocations = [ZERO] * len(completed)
        for source in undated_lots:
            budget = source.units
            cap = source.original_units or source.units
            for idx in range(len(completed) - 1, -1, -1):
                if budget <= ZERO:
                    break
                info = completed[idx]
                row = info["row"]
                orig_units = Decimal(str(row["units"]))
                purchase = id(info["lot"])
                done = self.undated_marked.get((id(source), purchase), ZERO)
                take = min(budget, orig_units - allocations[idx], cap - done)
                if take <= ZERO:
                    continue
                allocations[idx] += take
                self.undated_marked[(id(source), purchase)] = done + take
                budget -= take
        for idx in range(len(completed) - 1, -1, -1):
            take_unknown = allocations[idx]
            if take_unknown <= ZERO:
                continue
            info = completed[idx]
            row = info["row"]
            orig_units = Decimal(str(row["units"]))
            row_index = next(i for i, r in enumerate(self.rows) if r is row)
            if take_unknown == orig_units:
                unknown_row = {
                    **row,
                    "acquired": None,
                    "bought_by": None,
                    "term": "UNKNOWN",
                    "section": None,
                    "cost": None,
                    "gain": None,
                    "rate_percent": None,
                    "evidence": "Unverified",
                }
                for key in ("held_from", "loss_ignored", "cost_adjustment"):
                    unknown_row.pop(key, None)
                self.rows[row_index : row_index + 1] = [unknown_row]
                self.completed_rows.remove(info)
                if row in self.today_rows:
                    ti = self.today_rows.index(row)
                    self.today_rows[ti : ti + 1] = [unknown_row]
            else:
                known_units = orig_units - take_unknown
                sale_total = Decimal(str(row["sale_amount"]))
                cost_total = Decimal(str(row["cost"]))
                unknown_sale = money(sale_total * take_unknown / orig_units)
                known_sale = money(sale_total) - unknown_sale
                unknown_cost = money(cost_total * take_unknown / orig_units)
                known_cost = money(cost_total) - unknown_cost
                known_gain = known_sale - known_cost
                unknown_row = {
                    **row,
                    "units": unit_text(take_unknown),
                    "acquired": None,
                    "bought_by": None,
                    "term": "UNKNOWN",
                    "section": None,
                    "sale_amount": money_text(unknown_sale),
                    "cost": None,
                    "gain": None,
                    "rate_percent": None,
                    "evidence": "Unverified",
                }
                for key in ("held_from", "loss_ignored", "cost_adjustment"):
                    unknown_row.pop(key, None)
                known_row = {
                    **row,
                    "units": unit_text(known_units),
                    "sale_amount": money_text(known_sale),
                    "cost": money_text(known_cost),
                    "gain": money_text(known_gain),
                    "evidence": "Unverified",
                }
                self.rows[row_index : row_index + 1] = [unknown_row, known_row]
                info["row"] = known_row
                info["units"] = known_units
                info["gain"] = known_gain
                if row in self.today_rows:
                    ti = self.today_rows.index(row)
                    self.today_rows[ti : ti + 1] = [unknown_row, known_row]

    # ----------------------------------------------------------------------------------------
    # Corporate actions
    # ----------------------------------------------------------------------------------------

    def _apply_split(self, ca: dict) -> None:
        # A split changes the units; past in-doubt marks are in old units (as the app clears its
        # InDoubt counts after a split or bonus).
        self.undated_marked.clear()
        ex_date = date.fromisoformat(str(ca["ex_date"]))
        num_s, den_s = str(ca["ratio"]).split(":", 1)
        num, den = Decimal(num_s), Decimal(den_s)
        instrument = str(ca["instrument"])
        for (_account, inst), queue in list(self.lots.items()):
            if inst != instrument:
                continue
            for lot in queue:
                if lot.acq_date < ex_date and lot.units > ZERO and den > ZERO:
                    lot.units = lot.units * num / den
                    lot.split_date = ex_date

    def _apply_bonus(self, ca: dict) -> None:
        self.undated_marked.clear()
        ex_date = date.fromisoformat(str(ca["ex_date"]))
        allot = date.fromisoformat(str(ca["allotment_date"])) if ca.get("allotment_date") else None
        record = date.fromisoformat(str(ca["record_date"])) if ca.get("record_date") else None
        num_s, den_s = str(ca["ratio"]).split(":", 1)
        num, den = Decimal(num_s), Decimal(den_s)
        instrument = str(ca["instrument"])
        action = BonusAction(
            source_id=str(ca["id"]),
            instrument=instrument,
            ex_date=ex_date,
            record_date=record,
            allotment_date=allot,
            num=num,
            den=den,
        )
        self.bonus_actions[action.source_id] = action
        kind = self.kind_of(instrument)
        for (account, inst), queue in self.lots.items():
            if inst != instrument:
                continue
            held = sum((lot.units for lot in queue if lot.acq_date < ex_date), ZERO)
            if held <= ZERO:
                continue
            bonus_units = held * num / den
            if kind in ("equity", "etf"):
                bonus_units = bonus_units.to_integral_value(rounding=ROUND_FLOOR)
            if bonus_units <= ZERO:
                continue
            if allot is not None and allot > ex_date:
                action.pending[account] = bonus_units
                self.pending_credits[allot].append((action, account, bonus_units))
            else:
                self._credit_bonus_lot(ca, action, account, bonus_units, ex_date)

    def _credit_bonus_lot(self, ca: dict, action: BonusAction, account: str, units: Decimal, credit_date: date) -> None:
        lot = Lot(
            account=account,
            instrument=action.instrument,
            units=units,
            cost=ZERO,
            acq_date=credit_date,
            queue_date=credit_date,
            bought_by=action.source_id,
            event_type="BONUS",
            bonus_action_id=action.source_id,
            bonus_record_date=action.record_date or action.ex_date,
            bonus_ex_date=action.ex_date,
        )
        self._append_lot(lot)

    def _lot_fmv_total(self, lot: Lot, instrument: str) -> Decimal | None:
        if lot.fmv_carried:
            return lot.fmv_per_unit * lot.units if lot.fmv_per_unit is not None else None
        raw = self.facts_of(instrument).get("fmv_31_jan_2018")
        return Decimal(str(raw)) * lot.units if raw is not None else None

    def _apply_merger(self, ca: dict) -> None:
        ex_date = date.fromisoformat(str(ca["ex_date"]))
        num_s, den_s = str(ca["ratio"]).split(":", 1)
        num, den = Decimal(num_s), Decimal(den_s)
        old = str(ca["instrument"])
        new = str(ca.get("resulting_instrument"))
        target_kind = self.kind_of(new)
        before_ref = ex_date <= GRANDFATHER_CUTOFF
        for (account, inst), queue in list(self.lots.items()):
            if inst != old:
                continue
            eligible = sorted(
                [lot for lot in queue if lot.acq_date < ex_date and lot.units > ZERO],
                key=lambda lot: (lot.queue_date, lot.acq_date, lot.bought_by or ""),
            )
            if not eligible or den <= ZERO or num <= ZERO:
                continue
            with localcontext() as ctx:
                ctx.prec = 60
                total_old = sum((lot.units for lot in eligible), ZERO)
                scaled = total_old * num / den
                credited = (
                    scaled.to_integral_value(rounding=ROUND_FLOOR)
                    if target_kind in ("equity", "etf")
                    else scaled
                )
            if credited <= ZERO:
                sale_id = f"#merger:{ca['id']}:{account}"
                self.synthetic_sale_dates[sale_id] = ex_date
                for lot in eligible:
                    self._remove_lot(account, old, lot)
                    self._add_row(
                        {
                            "sale": sale_id,
                            "units": unit_text(lot.units),
                            "acquired": lot.acq_date.isoformat() if lot.acquired_known else None,
                            "bought_by": lot.bought_by if lot.acquired_known else None,
                            "term": "UNKNOWN",
                            "section": None,
                            "sale_amount": None,
                            "cost": money_text(lot.cost) if lot.cost_known else None,
                            "gain": None,
                            "rate_percent": None,
                            "evidence": "Unverified",
                        }
                    )
                continue
            parts = _share_out_units(eligible, credited)
            for lot, new_units in zip(eligible, parts, strict=True):
                fmv_total = None if before_ref else self._lot_fmv_total(lot, old)
                self._remove_lot(account, old, lot)
                lot.instrument = new
                lot.units = new_units
                lot.queue_date = ex_date
                if before_ref:
                    lot.fmv_carried = False
                    lot.fmv_per_unit = None
                else:
                    lot.fmv_carried = True
                    lot.fmv_per_unit = (
                        fmv_total / new_units if fmv_total is not None and new_units > ZERO else None
                    )
                    if fmv_total is not None:
                        lot.fmv_unverified = True
                self._append_lot(lot)

    def _apply_demerger(self, ca: dict) -> None:
        ex_date = date.fromisoformat(str(ca["ex_date"]))
        num_s, den_s = str(ca["ratio"]).split(":", 1)
        num, den = Decimal(num_s), Decimal(den_s)
        old = str(ca["instrument"])
        new = str(ca.get("resulting_instrument"))
        target_kind = self.kind_of(new)
        before_ref = ex_date <= GRANDFATHER_CUTOFF
        share = Decimal(str(ca.get("cost_share_percent") or "0")) / HUNDRED
        for (account, inst), queue in list(self.lots.items()):
            if inst != old:
                continue
            eligible = sorted(
                [lot for lot in queue if lot.acq_date < ex_date and lot.units > ZERO],
                key=lambda lot: (lot.queue_date, lot.acq_date, lot.bought_by or ""),
            )
            if not eligible or den <= ZERO or num <= ZERO:
                continue
            with localcontext() as ctx:
                ctx.prec = 60
                total_old = sum((lot.units for lot in eligible), ZERO)
                scaled = total_old * num / den
                credited = (
                    scaled.to_integral_value(rounding=ROUND_FLOOR)
                    if target_kind in ("equity", "etf")
                    else scaled
                )
            if credited <= ZERO:
                continue
            parts = _share_out_units(eligible, credited)
            for lot, new_units in zip(eligible, parts, strict=True):
                base_cost = lot.cost - lot.fees
                new_base_cost = min(base_cost, max(ZERO, money(base_cost * share)))
                new_fees = min(lot.fees, max(ZERO, money(lot.fees * share)))
                new_cost = new_base_cost + new_fees
                new_adj = min(lot.bonus_adjustment, max(ZERO, money(lot.bonus_adjustment * share)))
                fmv_total = None if before_ref else self._lot_fmv_total(lot, old)
                if before_ref:
                    new_fmv_unit = None
                    new_fmv_carried = False
                    new_fmv_unverified = lot.fmv_unverified
                else:
                    new_fmv_carried = True
                    if fmv_total is not None:
                        child_fmv = fmv_total * share
                        parent_fmv = fmv_total - child_fmv
                        new_fmv_unit = child_fmv / new_units if new_units > ZERO else None
                        lot.fmv_carried = True
                        lot.fmv_per_unit = parent_fmv / lot.units if lot.units > ZERO else None
                        lot.fmv_unverified = True
                        new_fmv_unverified = True
                    else:
                        new_fmv_unit = None
                        lot.fmv_carried = True
                        lot.fmv_per_unit = None
                        new_fmv_unverified = lot.fmv_unverified
                new_lot = Lot(
                    account=account,
                    instrument=new,
                    units=new_units,
                    cost=new_cost,
                    fees=new_fees,
                    acq_date=lot.acq_date,
                    queue_date=ex_date,
                    bought_by=lot.bought_by,
                    acquired_known=lot.acquired_known,
                    cost_known=lot.cost_known,
                    event_type="DEMERGER",
                    split_date=lot.split_date,
                    bonus_action_id=lot.bonus_action_id,
                    bonus_adjustment=new_adj,
                    unverified_transfer=lot.unverified_transfer,
                    bonus_affected=lot.bonus_affected,
                    sgb_primary=lot.sgb_primary,
                    fmv_per_unit=new_fmv_unit,
                    fmv_carried=new_fmv_carried,
                    fmv_unverified=new_fmv_unverified,
                )
                lot.cost -= new_cost
                lot.fees -= new_fees
                lot.bonus_adjustment -= new_adj
                self._append_lot(new_lot)

    # ----------------------------------------------------------------------------------------
    # Bonus stripping at the end of a sale day
    # ----------------------------------------------------------------------------------------

    def _apply_bonus_stripping(self, day: date) -> None:
        if not self.today_rows or not self.bonus_actions:
            return
        # Find qualifying loss sales of original lots bought within 3 months before the record date.
        for action in self.bonus_actions.values():
            if action.record_date is None and action.ex_date is None:
                continue
            record = action.record_date or action.ex_date
            instrument = action.instrument
            kind = self.kind_of(instrument)
            # Shares cover only sales from FY 2022-23; mutual-fund units (including ETFs) every year.
            if kind not in ("equity", "etf", "mutual_fund"):
                continue
            window_start = add_months(record, -3)
            window_end = add_months(record, 9)
            qualifying_by_pan: dict[str, list[tuple[dict, Decimal]]] = defaultdict(list)
            for info in list(self.completed_rows):
                if info["row"] not in self.today_rows:
                    continue
                if info["instrument"] != instrument or info["sell_date"] != day:
                    continue
                if kind == "equity" and day < date(2022, 4, 1):
                    continue
                lot: Lot = info["lot"]
                if lot.bonus_action_id is not None:
                    continue
                if day <= record or day > window_end:
                    continue
                if not (window_start <= lot.acq_date < record and lot.acq_date < action.ex_date):
                    continue
                gain = Decimal(str(info["row"]["gain"]))
                if gain >= ZERO:
                    continue
                qualifying_by_pan[str(info["pan"])].append((info, -gain))
            for pan, qualifying in qualifying_by_pan.items():
                bonus_lots = [
                    lot
                    for (acct, inst), queue in self.lots.items()
                    if inst == instrument and self.accounts.get(acct) == pan
                    for lot in queue
                    if lot.bonus_action_id == action.source_id and lot.units > ZERO
                ]
                bonus_total = sum((lot.units for lot in bonus_lots), ZERO)
                if bonus_total <= ZERO:
                    continue
                total_ignored = ZERO
                for info, loss in qualifying:
                    row = info["row"]
                    row["gain"] = "0.00"
                    row["loss_ignored"] = money_text(loss)
                    row["evidence"] = "Unverified"
                    info["gain"] = ZERO
                    info["_loss_ignored"] = loss
                    total_ignored += loss
                allocated = ZERO
                for idx, lot in enumerate(bonus_lots):
                    if idx == len(bonus_lots) - 1:
                        share = money(total_ignored - allocated)
                    else:
                        share = money(total_ignored * lot.units / bonus_total)
                        allocated += share
                    lot.cost += share
                    lot.bonus_adjustment += share
                    lot.bonus_affected = True
        self.today_rows = []

    # ----------------------------------------------------------------------------------------
    # Run the ledger
    # ----------------------------------------------------------------------------------------

    def run(self) -> None:
        txs = self.inputs.get("transactions", [])
        days: set[date] = {date.fromisoformat(str(tx["date"])) for tx in txs}
        for ca in self.actions:
            days.add(date.fromisoformat(str(ca["ex_date"])))
            if ca.get("allotment_date"):
                days.add(date.fromisoformat(str(ca["allotment_date"])))
        for day in sorted(days):
            self.today_rows = []
            # Pending bonus credits arrive before the day's transactions.
            for action, account, units in self.pending_credits.pop(day, []):
                ca = next(c for c in self.actions if str(c["id"]) == action.source_id)
                self._credit_bonus_lot(ca, action, account, units, day)
            # Corporate actions run before the day's trades.
            todays_actions = [
                ca for ca in self.actions if date.fromisoformat(str(ca["ex_date"])) == day
            ]
            rank = {"SPLIT": 0, "DEMERGER": 1}
            todays_actions.sort(key=lambda ca: (rank.get(str(ca["kind"]).upper(), 2), str(ca["id"])))
            for ca in todays_actions:
                kind = str(ca["kind"]).upper()
                if kind == "SPLIT":
                    self._apply_split(ca)
                elif kind == "BONUS":
                    self._apply_bonus(ca)
                elif kind == "MERGER":
                    self._apply_merger(ca)
                elif kind == "DEMERGER":
                    self._apply_demerger(ca)
            day_txs = [tx for tx in txs if date.fromisoformat(str(tx["date"])) == day]
            self._process_day_transactions(day, day_txs)
            self._apply_bonus_stripping(day)

    def _process_day_transactions(self, day: date, txs: list[dict]) -> None:
        # Same-day speculative matching for equity and ETF buys/sells in one account.
        same_day_groups: dict[tuple[str, str], dict[str, list[dict]]] = defaultdict(
            lambda: {"BUY": [], "SELL": []}
        )
        for tx in txs:
            ttype = str(tx["type"]).upper()
            if ttype not in ("BUY", "SELL"):
                continue
            inst_key = tx.get("instrument")
            if self.kind_of(inst_key) not in ("equity", "etf"):
                continue
            same_day_groups[(str(tx["account"]), str(inst_key))][ttype].append(tx)
        handled_ids: set[str] = set()
        for (account, instrument), group in same_day_groups.items():
            buys = sorted(group["BUY"], key=lambda t: str(t["id"]))
            sells = sorted(group["SELL"], key=lambda t: str(t["id"]))
            buy_units = sum((Decimal(str(t["units"])) for t in buys), ZERO)
            sell_units = sum((Decimal(str(t["units"])) for t in sells), ZERO)
            matched = min(buy_units, sell_units)
            if matched <= ZERO:
                continue

            def fill(tx: dict) -> dict:
                return {
                    "tx": tx,
                    "units": Decimal(str(tx["units"])),
                    "amount": Decimal(str(tx["amount"])),
                    "fees": Decimal(str(tx["charges"])),
                    "stt": Decimal(str(tx.get("stt", "0"))),
                    "orig_units": Decimal(str(tx["units"])),
                }

            buy_fills = [fill(t) for t in buys]
            sell_fills = [fill(t) for t in sells]
            remaining_match = matched
            bi = si = 0
            while remaining_match > ZERO and bi < len(buy_fills) and si < len(sell_fills):
                b, sl = buy_fills[bi], sell_fills[si]
                take = min(remaining_match, b["units"], sl["units"])
                if take == b["units"]:
                    b_amt, b_fee, b_stt = b["amount"], b["fees"], b["stt"]
                else:
                    frac = take / b["units"]
                    b_amt, b_fee, b_stt = b["amount"] * frac, b["fees"] * frac, b["stt"] * frac
                    b["amount"] -= b_amt
                    b["fees"] -= b_fee
                    b["stt"] -= b_stt
                if take == sl["units"]:
                    s_amt, s_fee, s_stt = sl["amount"], sl["fees"], sl["stt"]
                else:
                    frac = take / sl["units"]
                    s_amt, s_fee, s_stt = (
                        sl["amount"] * frac,
                        sl["fees"] * frac,
                        sl["stt"] * frac,
                    )
                    sl["amount"] -= s_amt
                    sl["fees"] -= s_fee
                    sl["stt"] -= s_stt
                b["units"] -= take
                sl["units"] -= take
                remaining_match -= take
                sale_q, fee_q = money(s_amt), money(s_fee)
                buy_q, buy_fee_q = money(b_amt), money(b_fee)
                gain_q = sale_q - fee_q - buy_q - buy_fee_q
                spec_row = {
                    "sale": str(sl["tx"]["id"]),
                    "units": unit_text(take),
                    "acquired": day.isoformat(),
                    "bought_by": str(b["tx"]["id"]),
                    "term": "SPECULATIVE",
                    "section": None,
                    "sale_amount": money_text(sale_q - fee_q),
                    "cost": money_text(buy_q + buy_fee_q),
                    "gain": money_text(gain_q),
                    "rate_percent": None,
                    "evidence": "Unverified",
                }
                self._add_row(spec_row)
                self.speculative_rows.append(
                    {"pan": self.accounts[account], "fy": indian_fy(day), "gain": gain_q}
                )
                if b["units"] <= ZERO:
                    bi += 1
                if sl["units"] <= ZERO:
                    si += 1
            if matched > ZERO:
                self.speculative_seen.add((account, instrument))
            for b in buy_fills:
                if b["units"] <= ZERO:
                    continue
                self._new_purchase_lot(
                    b["tx"],
                    account=account,
                    instrument=instrument,
                    units=b["units"],
                    amount=b["amount"],
                    fees=b["fees"],
                    lot_date=day,
                    acquired_known=True,
                    cost_known=True,
                    acq_date=day,
                    bought_by=str(b["tx"]["id"]),
                )
            for sl in sell_fills:
                if sl["units"] <= ZERO:
                    continue
                self._dispose(
                    tx=sl["tx"],
                    account=account,
                    instrument=instrument,
                    units=sl["units"],
                    sale_amount=sl["amount"],
                    fees=sl["fees"],
                    stt=sl["stt"],
                )
            for tx in [*buys, *sells]:
                handled_ids.add(str(tx["id"]))
        # Every other transaction, in a deterministic date/priority order.
        def prio(tx: dict) -> int:
            t = str(tx["type"]).upper()
            if t in ("OPENING_BALANCE", "BUY", "TRANSFER_IN", "SGB_ISSUE"):
                return 1
            if t in ("SELL", "REDEMPTION", "SGB_MATURITY", "SGB_PREMATURE", "TRANSFER_OUT"):
                return 2
            return 3

        for tx in sorted(txs, key=lambda t: (prio(t), str(t["id"]))):
            if str(tx["id"]) in handled_ids:
                continue
            account = str(tx["account"])
            inst_key = tx.get("instrument")
            instrument = "__epf__" if inst_key is None else str(inst_key)
            units = Decimal(str(tx.get("units", "0")))
            amount = Decimal(str(tx.get("amount", "0")))
            fees = Decimal(str(tx.get("charges", "0")))
            ttype = str(tx["type"]).upper()
            if ttype == "BUY":
                self._new_purchase_lot(
                    tx, account=account, instrument=instrument, units=units, amount=amount,
                    fees=fees, lot_date=day, acquired_known=True, cost_known=True,
                    acq_date=day, bought_by=str(tx["id"]),
                )
            elif ttype == "SIP":
                self._new_purchase_lot(
                    tx, account=account, instrument=instrument, units=units, amount=amount,
                    fees=fees, lot_date=day, acquired_known=True, cost_known=True,
                    acq_date=day, bought_by=str(tx["id"]),
                )
            elif ttype == "OPENING_BALANCE":
                facts = tx.get("facts") or {}
                acquired_known = bool(facts.get("acquired_known", False))
                cost_known = bool(facts.get("cost_known", False))
                acquired_on = (
                    date.fromisoformat(str(facts["acquired_on"]))
                    if facts.get("acquired_on")
                    else None
                )
                lot = Lot(
                    account=account,
                    instrument=instrument,
                    units=units,
                    cost=amount + fees if cost_known else ZERO,
                    fees=fees if cost_known else ZERO,
                    acq_date=acquired_on or day,
                    queue_date=acquired_on or day,
                    bought_by=str(tx["id"]),
                    acquired_known=acquired_known,
                    cost_known=cost_known,
                    event_type="OPENING_LOT",
                )
                self._append_lot(lot)
            elif ttype == "SGB_ISSUE":
                self._new_purchase_lot(
                    tx, account=account, instrument=instrument, units=units, amount=amount,
                    fees=fees, lot_date=day, acquired_known=True, cost_known=True,
                    acq_date=day, bought_by=str(tx["id"]),
                )
            elif ttype in ("SELL", "REDEMPTION", "SGB_MATURITY", "SGB_PREMATURE"):
                self._dispose(
                    tx=tx, account=account, instrument=instrument, units=units,
                    sale_amount=amount, fees=fees,
                    stt=Decimal(str(tx.get("stt", "0"))),
                )
            elif ttype == "TRANSFER_OUT":
                out_id = str(tx["id"])
                slices: list[dict] = []
                remaining = units
                while remaining > ZERO:
                    lots = self._ordered_lots(account, instrument)
                    if not lots:
                        break
                    lot = lots[0]
                    take = min(remaining, lot.units)
                    if take == lot.units:
                        slice_cost = lot.cost
                        slice_fees = lot.fees
                        slice_adj = lot.bonus_adjustment
                        self._remove_lot(account, instrument, lot)
                        lot.cost = ZERO
                        lot.fees = ZERO
                        lot.units = ZERO
                    else:
                        frac = take / lot.units
                        slice_cost = min(lot.cost, max(ZERO, money(lot.cost * frac)))
                        slice_fees = min(lot.fees, slice_cost, max(ZERO, money(lot.fees * frac)))
                        slice_adj = min(
                            lot.bonus_adjustment,
                            max(ZERO, money(lot.bonus_adjustment * frac)),
                        )
                        lot.cost -= slice_cost
                        lot.fees -= slice_fees
                        lot.units -= take
                        lot.bonus_adjustment -= slice_adj
                    slices.append(
                        {
                            "lot": lot,
                            "units": take,
                            "cost": slice_cost,
                            "fees": slice_fees,
                            "adjustment": slice_adj,
                        }
                    )
                    remaining -= take
                self.carried_slices[out_id] = slices
            elif ttype == "TRANSFER_IN":
                in_id = str(tx["id"])
                out_id = next((o for o, i in self.transfer_pairs_out.items() if i == in_id), None)
                slices = self.carried_slices.get(out_id or "", [])
                if slices:
                    for item in slices:
                        src: Lot = item["lot"]
                        lot = Lot(
                            account=account,
                            instrument=instrument,
                            units=item["units"],
                            cost=item["cost"],
                            fees=item["fees"],
                            acq_date=src.acq_date,
                            queue_date=day,
                            bought_by=src.bought_by,
                            acquired_known=src.acquired_known,
                            cost_known=src.cost_known,
                            event_type="TRANSFER_IN",
                            split_date=src.split_date,
                            bonus_action_id=src.bonus_action_id,
                            bonus_adjustment=item["adjustment"],
                            bonus_affected=src.bonus_affected,
                            unverified_transfer=True,
                            sgb_primary=src.sgb_primary,
                            fmv_per_unit=src.fmv_per_unit,
                            fmv_carried=src.fmv_carried,
                            fmv_unverified=src.fmv_unverified,
                        )
                        self._append_lot(lot)
                else:
                    # An unmatched incoming transfer has unknown cost and purchase date.
                    lot = Lot(
                        account=account,
                        instrument=instrument,
                        units=units,
                        cost=ZERO,
                        acq_date=day,
                        queue_date=day,
                        bought_by=str(tx["id"]),
                        acquired_known=False,
                        cost_known=False,
                        event_type="TRANSFER_IN",
                    )
                    self._append_lot(lot)



# ----------------------------------------------------------------------------------------------
# Income: dividends and EPF interest
# ----------------------------------------------------------------------------------------------


def _income_calculation(inputs: dict, fys: list[str]) -> tuple[dict[str, Decimal], dict[str, dict[str, str]]]:
    accounts = {str(a["id"]): str(a["pan"]).upper() for a in inputs.get("accounts", [])}
    account_kinds = {str(a["id"]): str(a.get("kind", "")) for a in inputs.get("accounts", [])}
    instruments = {str(i["id"]): i for i in inputs.get("instruments", [])}
    txs = inputs.get("transactions", [])
    pan_list = [str(p["pan"]).upper() for p in inputs.get("people", [])]
    keys = (
        "exempt_dividend",
        "taxable_dividend",
        "epf_taxable_interest",
        "epf_exempt_interest",
    )
    per_fy = {fy: {k: ZERO for k in keys} for fy in fys}

    def inst_kind(tx: dict) -> str:
        key = tx.get("instrument")
        if key is None:
            return "epf"
        inst = instruments.get(str(key)) or {}
        raw = str(inst.get("kind", "equity")).lower()
        return {"gold_bond": "sgb"}.get(raw, raw)

    # Dividends, grouped per person and FY (the s.115BBDA threshold is per person per FY).
    divs: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for tx in txs:
        if str(tx["type"]).upper() != "DIVIDEND":
            continue
        d = date.fromisoformat(str(tx["date"]))
        fy = indian_fy(d)
        if fy in per_fy:
            divs[(accounts[str(tx["account"])], fy)].append(tx)
    for (_pan, fy), items in divs.items():
        items.sort(key=lambda t: (str(t["date"]), str(t["id"])))
        used = ZERO
        for tx in items:
            amt = money(Decimal(str(tx["amount"])))
            d = date.fromisoformat(str(tx["date"]))
            facts = tx.get("facts") or {}
            if d >= date(2020, 4, 1):
                per_fy[fy]["taxable_dividend"] += amt
            else:
                kind = inst_kind(tx)
                inst_obj = instruments.get(str(tx.get("instrument"))) or {}
                isin = str(inst_obj.get("isin") or "").strip().upper()
                amfi_code = str(inst_obj.get("amfi_code") or "").strip()
                indian_fund = isin.startswith("INF") or (
                    kind in ("mutual_fund", "etf") and not isin and bool(amfi_code)
                )
                domestic_company = facts.get("payer") == "domestic_company" or (
                    kind == "equity" and isin.startswith(("INE", "IN9"))
                )
                if indian_fund:
                    # Pre-1-Apr-2020 MF/ETF IDCW was wholly exempt under s.10(35) (no s.115BBDA cap).
                    per_fy[fy]["exempt_dividend"] += amt
                elif domestic_company:
                    if d >= date(2016, 4, 1):
                        remaining = max(ZERO, Decimal("1000000") - used)
                        exempt_part = min(amt, remaining)
                        used += exempt_part
                        per_fy[fy]["exempt_dividend"] += exempt_part
                        per_fy[fy]["taxable_dividend"] += amt - exempt_part
                    else:
                        per_fy[fy]["exempt_dividend"] += amt
                else:
                    per_fy[fy]["taxable_dividend"] += amt

    # EPF: contributions and interest, per PAN.
    epf_txs = [
        tx
        for tx in txs
        if str(tx["type"]).upper() in ("CONTRIBUTION", "INTEREST")
        and (inst_kind(tx) == "epf" or account_kinds.get(str(tx["account"])) == "epf")
    ]
    by_pan: dict[str, list[dict]] = defaultdict(list)
    for tx in epf_txs:
        by_pan[accounts[str(tx["account"])]].append(tx)
    for pan in pan_list:
        items = sorted(by_pan.get(pan, []), key=lambda t: (str(t["date"]), str(t["id"])))
        if not items:
            continue
        # The 5 L limit applies only when every contribution of that FY records both parts and
        # the employer's part is 0 in all of them.
        contributions_by_fy: dict[str, list[dict]] = defaultdict(list)
        for tx in items:
            if str(tx["type"]).upper() != "CONTRIBUTION":
                continue
            d = date.fromisoformat(str(tx["date"]))
            if d >= EPF_2021:
                contributions_by_fy[indian_fy(d)].append(tx)
        no_employer: dict[str, bool] = {}
        for fy, contributions in contributions_by_fy.items():
            ok = True
            for tx in contributions:
                facts = tx.get("facts") or {}
                if "employee" not in facts or "employer" not in facts:
                    ok = False
                    break
                if Decimal(str(facts["employer"])) != ZERO:
                    ok = False
                    break
            no_employer[fy] = ok
        taxable_corpus = ZERO
        exempt_corpus = ZERO
        used_by_fy: dict[str, Decimal] = defaultdict(lambda: ZERO)
        for tx in items:
            d = date.fromisoformat(str(tx["date"]))
            fy = indian_fy(d)
            facts = tx.get("facts") or {}
            if str(tx["type"]).upper() == "CONTRIBUTION":
                total = Decimal(str(tx["amount"]))
                if d < EPF_2021:
                    exempt_corpus += total
                    continue
                emp = Decimal(str(facts["employee"])) if "employee" in facts else total
                emplr = Decimal(str(facts["employer"])) if "employer" in facts else ZERO
                threshold = EPF_LIMIT_NO_EMPLOYER if no_employer.get(fy, False) else EPF_LIMIT
                used = used_by_fy[fy]
                headroom = max(ZERO, threshold - used)
                emp_exempt = min(emp, headroom)
                emp_taxable = emp - emp_exempt
                used_by_fy[fy] = used + emp
                exempt_corpus += emp_exempt + emplr
                taxable_corpus += emp_taxable
            else:
                amt = money(Decimal(str(tx["amount"])))
                total_corpus = taxable_corpus + exempt_corpus
                if d >= EPF_2021 and (total_corpus <= ZERO):
                    continue
                if total_corpus > ZERO and taxable_corpus > ZERO:
                    tax_int = money(amt * taxable_corpus / total_corpus)
                else:
                    tax_int = ZERO
                tax_int = max(ZERO, min(amt, tax_int))
                ex_int = amt - tax_int
                taxable_corpus += tax_int
                exempt_corpus += ex_int
                if fy in per_fy:
                    per_fy[fy]["epf_taxable_interest"] += tax_int
                    per_fy[fy]["epf_exempt_interest"] += ex_int

    flat = {k: sum((per_fy[fy][k] for fy in fys), ZERO) for k in keys}
    by_fy = {
        fy: {k: money_text(per_fy[fy][k]) or "0.00" for k in keys} for fy in fys
    }
    return flat, by_fy


# ----------------------------------------------------------------------------------------------
# Set-off, exemption and totals
# ----------------------------------------------------------------------------------------------


def exemption_limit(fy: str) -> Decimal:
    start = int(fy.split("-")[0])
    return Decimal("100000") if start < 2024 else Decimal("125000")


def _solve_pan(entries: list[dict], fy: str) -> dict[str, Decimal]:
    groups: dict[tuple[str, Decimal | None], Decimal] = defaultdict(lambda: ZERO)
    for info in entries:
        if info.get("loss_not_set_off"):
            continue
        section = info["section"]
        if section not in ("111A", "112A", "112", "SLAB"):
            continue
        rate = None if section == "SLAB" else info["rate"]
        groups[(section, rate)] += Decimal(str(info["gain"]))
    # Net a 112A result with a 112 result at the same rate first, as Form ITR-2 does.
    for key in list(groups):
        bucket, rate = key
        if bucket == "112A":
            other = ("112", rate)
            a, b = groups[key], groups.get(other, ZERO)
            if (a > ZERO) != (b > ZERO):
                used = min(abs(a), abs(b))
                groups[key] -= used if a > ZERO else -used
                groups[other] -= used if b > ZERO else -used
    short_loss = sum(
        (-g for (b, _), g in groups.items() if g < ZERO and b in ("111A", "SLAB")), ZERO
    )
    long_loss = sum(
        (-g for (b, _), g in groups.items() if g < ZERO and b in ("112A", "112")), ZERO
    )
    pools = [key for key, gain in groups.items() if gain > ZERO]
    infinity = Decimal("999999999")

    def pool_key(pool: tuple[str, Decimal | None]) -> tuple[object, ...]:
        bucket, rate = pool
        return (
            bucket != "112A",
            infinity if rate is None else rate,
            bucket not in ("112A", "112"),
        )

    ordered_pools = sorted(pools, key=pool_key)
    limit = exemption_limit(fy)
    anything = ("111A", "SLAB", "112A", "112")

    def run(order: list[tuple[Decimal, tuple[str, ...]]]) -> dict[str, Decimal]:
        left = {p: groups[p] for p in pools}
        unused_loss = ZERO
        for loss, buckets in order:
            remaining = loss
            for pool in ordered_pools:
                if remaining <= ZERO:
                    break
                if pool[0] not in buckets:
                    continue
                used = min(remaining, left[pool])
                left[pool] -= used
                remaining -= used
            unused_loss += remaining
        exemption_left = limit
        tax_112a = ZERO
        after_112a = ZERO
        for pool in sorted(
            (p for p in pools if p[0] == "112A"), key=lambda p: p[1] or ZERO
        ):
            gain = left[pool]
            covered = min(exemption_left, gain)
            exemption_left -= covered
            after_112a += gain
            tax_112a += (gain - covered) * (pool[1] or ZERO) / HUNDRED
        tax_111a = sum(
            (left[p] * (p[1] or ZERO) / HUNDRED for p in pools if p[0] == "111A"), ZERO
        )
        tax_112 = sum(
            (left[p] * (p[1] or ZERO) / HUNDRED for p in pools if p[0] == "112"), ZERO
        )
        slab_left = sum((left[p] for p in pools if p[0] == "SLAB"), ZERO)
        exemption_used = min(after_112a, limit)
        return {
            "tax_111a": tax_111a,
            "tax_112a": tax_112a,
            "tax_112": tax_112,
            "total_tax": tax_111a + tax_112a + tax_112,
            "exemption_used": exemption_used,
            "exemption_left": limit - exemption_used,
            "loss_carried_forward": unused_loss,
            "slab_left": slab_left,
        }

    short_first = run([(short_loss, anything), (long_loss, ("112A", "112"))])
    long_first = run([(long_loss, ("112A", "112")), (short_loss, anything)])
    chosen = long_first if long_first["total_tax"] > short_first["total_tax"] else short_first
    return chosen


def _finish(calc: Calculator, inputs: dict, fys: list[str]) -> dict:
    tx_dates = {
        str(tx["id"]): date.fromisoformat(str(tx["date"]))
        for tx in inputs.get("transactions", [])
    }
    tx_dates.update(calc.synthetic_sale_dates)
    rows = [
        dict(row)
        for row in calc.rows
        if row["sale"] in tx_dates and indian_fy(tx_dates[row["sale"]]) in fys
    ]
    people = [str(p["pan"]).upper() for p in inputs.get("people", [])]
    gain_keys = (
        "ltcg_112a",
        "stcg_111a",
        "ltcg_112",
        "slab_gains",
        "speculative",
        "exemption_used",
        "exemption_left",
        "loss_carried_forward",
        "estimated_tax",
    )
    per_pan: dict[str, dict[str, str]] = {}
    for pan in people:
        entries = [
            info
            for info in calc.completed_rows
            if info["pan"] == pan and info["fy"] in fys
        ]
        speculative = money(
            sum(
                (
                    Decimal(str(info["gain"]))
                    for info in calc.speculative_rows
                    if info["pan"] == pan and info["fy"] in fys
                ),
                ZERO,
            )
        )
        solve_by_fy = {}
        for fy in fys:
            fy_entries = [info for info in entries if info["fy"] == fy]
            solve_by_fy[fy] = _solve_pan(fy_entries, fy)
        exemption_used = sum(
            (money(v["exemption_used"]) for v in solve_by_fy.values()), ZERO
        )
        exemption_left = sum(
            (money(v["exemption_left"]) for v in solve_by_fy.values()), ZERO
        )
        loss_cf = sum(
            (money(v["loss_carried_forward"]) for v in solve_by_fy.values()), ZERO
        )
        est_tax = sum(
            (
                money(v["tax_111a"]) + money(v["tax_112a"]) + money(v["tax_112"])
                for v in solve_by_fy.values()
            ),
            ZERO,
        )
        totals = {
            "ltcg_112a": money(
                sum(
                    (
                        Decimal(str(info["gain"]))
                        for info in entries
                        if info["section"] == "112A"
                    ),
                    ZERO,
                )
            ),
            "stcg_111a": money(
                sum(
                    (
                        Decimal(str(info["gain"]))
                        for info in entries
                        if info["section"] == "111A"
                    ),
                    ZERO,
                )
            ),
            "ltcg_112": money(
                sum(
                    (
                        Decimal(str(info["gain"]))
                        for info in entries
                        if info["section"] == "112" and not info.get("loss_not_set_off")
                    ),
                    ZERO,
                )
            ),
            "slab_gains": money(
                sum(
                    (
                        Decimal(str(info["gain"]))
                        for info in entries
                        if info["section"] == "SLAB"
                    ),
                    ZERO,
                )
            ),
            "speculative": speculative,
            "exemption_used": money(exemption_used),
            "exemption_left": money(exemption_left),
            "loss_carried_forward": money(loss_cf),
            "estimated_tax": money(est_tax),
        }
        per_pan[pan] = {k: money_text(v) or "0.00" for k, v in totals.items()}
    flat: dict[str, object] = {}
    for key in gain_keys:
        flat[key] = money_text(
            sum((Decimal(str(per_pan[p][key])) for p in people), ZERO)
        )
    # Holdings: all open lots, including any unknown-cost lot.
    open_lots = [lot for queue in calc.lots.values() for lot in queue if lot.units > ZERO]
    units_held = sum((lot.units for lot in open_lots), ZERO)
    cost_held = (
        None
        if any(not lot.cost_known for lot in open_lots)
        else money_text(sum((lot.cost for lot in open_lots), ZERO))
    )
    flat["units_held"] = unit_text(units_held)
    flat["cost_held"] = cost_held
    income_flat, income_by_fy = _income_calculation(inputs, fys)
    for key in (
        "exempt_dividend",
        "taxable_dividend",
        "epf_taxable_interest",
        "epf_exempt_interest",
    ):
        flat[key] = money_text(income_flat[key])
    flat["by_pan"] = per_pan
    flat["by_financial_year"] = income_by_fy
    return {"rows": rows, "totals": flat}


def calculate(inputs: dict, financial_year: str) -> dict:
    """Run the independent calculator for one example's inputs and financial year(s)."""
    fys = parse_fys(str(financial_year))
    calc = Calculator(inputs=inputs, fys=fys)
    calc.run()
    return _finish(calc, inputs, fys)
