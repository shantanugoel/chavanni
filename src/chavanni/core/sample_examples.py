"""More examples for Sample Data mode: what a household can record, import, review and file.

`seed_demo.add_sample_examples` runs these after the core demo ledger. They go through the same
functions as real entries, so files can be read again or reversed and proposals can be approved.
Companies with a split or demerger are made up: a real one's corporate actions are public facts.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Any

from chavanni.core.alert_rules import evaluate_alert_rules, update_alert_rule
from chavanni.core.alerts import dismiss_alert, list_alerts
from chavanni.core.clock import indian_fy, today_ist
from chavanni.core.config import Config
from chavanni.core.db.connect import write_tx
from chavanni.core.extensions.corporate_action_proposer import run_corporate_action_proposer
from chavanni.core.extensions.plugins import toggle_plugin, update_plugin_settings
from chavanni.core.ingest.accounts import resolve_manual_account
from chavanni.core.ingest.parsers.mapped import analyze_mapping
from chavanni.core.ingest.pipeline import commit_import, preview_import
from chavanni.core.ledger.corporate_actions import create_action, parse_draft
from chavanni.core.ledger.mutations import insert_manual_event
from chavanni.core.nps import record_nps_charge, record_nps_contribution
from chavanni.core.review_queue import (
    approve_review_item,
    enqueue_statement,
    enqueue_transaction_change_set,
    preview_review_item,
    reject_review_item,
)
from chavanni.core.tax.residency import set_tax_residency
from chavanni.core.us_market_days import is_us_trading_day, last_us_trading_day

AARAV = "ABCDE1234F"
MEERA = "FGHIJ5678K"

ALPHA_ISIN = "INE000S01014"
FOODS_ISIN = "INE000S01022"
HOTELS_ISIN = "INE000S01030"

HDFC_BANK, ICICI_BANK, INFOSYS = "INE040A01034", "INE090A01021", "INE009A01021"
LARSEN, AIRTEL, SUN_PHARMA = "INE018A01030", "INE397D01024", "INE044A01036"

_CSV_COLUMNS = (
    "account", "pan", "kind", "isin", "ticker", "name", "event_type", "trade_date", "quantity",
    "price", "amount", "fees", "institution", "fd_reference", "annual_rate_pct", "opening_date",
    "maturity_date", "principal", "projected_maturity_value",
)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def weekday(day: date) -> date:
    """That day, or the Friday before it: exchanges are closed at weekends."""
    return day - timedelta(days=max(0, day.weekday() - 4))


def _previous_fy_start(today: date) -> date:
    return date((today.year if today.month >= 4 else today.year - 1) - 1, 4, 1)


def _csv(rows: Sequence[Mapping[str, object]]) -> bytes:
    lines = [",".join(_CSV_COLUMNS)]
    lines += [",".join(str(row.get(column, "")) for column in _CSV_COLUMNS) for row in rows]
    return ("\n".join(lines) + "\n").encode()


def _import(
    conn: sqlite3.Connection, config: Config, filename: str, raw: bytes, *,
    pan: str | None = None, recipe_id: str | None = None,
    mapping: Mapping[str, object] | None = None,
) -> int:
    """Import a made-up file and keep it, as the Import page does."""
    choices = {"recipe_id": recipe_id, "mapping": mapping}
    preview = preview_import(conn, raw, filename, **choices)
    confirmed: dict[str, str] = {}
    if pan is not None and preview.unconfirmed_accounts:
        confirmed = {account.account_key: pan for account in preview.unconfirmed_accounts}
        preview = preview_import(conn, raw, filename, pan_confirmations=confirmed, **choices)
    result = commit_import(conn, config, preview, raw, pan_confirmations=confirmed)
    if not result.inserted_events:
        raise ValueError(f"{filename} added nothing: {preview.warnings}")
    return result.import_file_id


def _instrument(conn: sqlite3.Connection, isin: str) -> int:
    row = conn.execute("SELECT id FROM instruments WHERE isin = ?", (isin,)).fetchone()
    if row is None:
        raise ValueError(f"No instrument {isin}.")
    return int(row["id"])


def _add_instrument(conn: sqlite3.Connection, kind: str, isin: str, name: str, **values: str) -> int:
    fields = {"kind": kind, "isin": isin, "name": name, "currency": "INR", **values}
    return int(
        conn.execute(
            f"INSERT INTO instruments ({', '.join(fields)}) VALUES ({', '.join('?' * len(fields))})",
            tuple(fields.values()),
        ).lastrowid
    )


def _describe(conn: sqlite3.Connection, isin: str, **values: str) -> None:
    """What the price feeds would fill in for a holding that came from a file."""
    conn.execute(
        f"UPDATE instruments SET {', '.join(f'{name} = ?' for name in values)} WHERE isin = ?",
        (*values.values(), isin),
    )


def _add_prices(
    conn: sqlite3.Connection, isin: str, points: Sequence[tuple[date, str]],
    *, source: str = "nse_bhavcopy",
) -> None:
    """A price every 10 days on straight lines between `points`, so returns never use an old one."""
    prices: dict[date, Decimal] = {}
    for (start, first), (end, last) in pairwise(points):
        days = (end - start).days
        for step in range(0, days, 10):
            change = (Decimal(last) - Decimal(first)) * step / days
            prices[start + timedelta(days=step)] = Decimal(first) + change
    end, last = points[-1]
    prices[end] = Decimal(last)
    instrument_id = _instrument(conn, isin)
    conn.executemany(
        "INSERT OR REPLACE INTO prices (instrument_id, as_of, source, price, prev_close, currency) "
        "VALUES (?, ?, ?, ?, ?, 'INR')",
        [
            (instrument_id, day.isoformat(), source, f"{price:.4f}", f"{price * Decimal('0.996'):.4f}")
            for day, price in prices.items()
        ],
    )


def _add_disclosure(
    conn: sqlite3.Connection, isin: str, weights: Mapping[str, str], month: str
) -> None:
    """A fund's monthly list of the shares it holds, and 5% cash, for Look-through."""
    insert = (
        "INSERT INTO mf_portfolio_holdings (scheme_id, month, holding_isin, holding_name, weight, "
        "asset_type, sector, market_cap, is_hedged, source) "
    )
    scheme = _instrument(conn, isin)
    for share, weight in weights.items():
        conn.execute(
            insert + "SELECT ?, ?, isin, name, ?, 'equity', sector, market_cap, 0, 'india_mf_info' "
            "FROM instruments WHERE isin = ?",
            (scheme, month, weight, share),
        )
    conn.execute(
        insert + "VALUES (?, ?, '', 'Cash & equivalents', '5', 'debt', NULL, NULL, 0, 'india_mf_info')",
        (scheme, month),
    )


def _account(
    conn: sqlite3.Connection, pan: str, external_id: str, *, kind: str = "equity",
    institution: str = "",
) -> int:
    _parsed, account = resolve_manual_account(
        conn, pan=pan, inst_kind=kind, institution=institution, external_id=external_id, now=_now()
    )
    assert account is not None
    return int(account["id"])  # type: ignore[index]


def _add_event(
    conn: sqlite3.Connection, account_id: int, instrument_id: int, event_type: str, day: date,
    quantity: str, price: str, *, amount: str | None = None, fees: str = "0",
    currency: str = "INR", detail: dict[str, object] | None = None,
) -> int:
    total = Decimal(amount) if amount is not None else Decimal(quantity) * Decimal(price)
    return insert_manual_event(
        conn, account_id=account_id, instrument_id=instrument_id, event_type=event_type,
        trade_date=day, quantity=Decimal(quantity), price=Decimal(price),
        amount=total.quantize(Decimal("0.01")), fees=Decimal(fees), now=_now(),
        currency=currency, detail=detail,
    )


# --- Files, imported and kept -------------------------------------------------------------------


def add_household_assets(conn: sqlite3.Connection, config: Config) -> None:
    """Jewellery, a plot and a bank's deposit balance: assets that no feed has a price for."""
    today = today_ist()
    jewellery = {"account": "Family locker", "pan": MEERA, "kind": "custom", "name": "Gold jewellery"}
    plot = {"account": "Property", "pan": AARAV, "kind": "custom", "name": "Plot of land"}
    opened = today - timedelta(days=240)
    rows = [
        {**jewellery, "event_type": "BUY", "trade_date": today - timedelta(days=1000),
         "quantity": 80, "price": 5900, "amount": 472000},
        {**jewellery, "event_type": "VALUATION", "trade_date": today - timedelta(days=370),
         "quantity": 80, "amount": 536000},
        {**jewellery, "event_type": "VALUATION", "trade_date": today,
         "quantity": 80, "amount": 604000},
        {**plot, "event_type": "BUY", "trade_date": today - timedelta(days=1050),
         "quantity": 1, "price": 1450000, "amount": 1450000},
        {**plot, "event_type": "VALUATION", "trade_date": today - timedelta(days=400),
         "quantity": 1, "amount": 1620000},
        {**plot, "event_type": "VALUATION", "trade_date": today - timedelta(days=20),
         "quantity": 1, "amount": 1750000},
        {"account": "Example Bank", "institution": "Example Bank", "pan": MEERA,
         "kind": "fixed_deposit", "name": "Example Bank Fixed Deposit", "event_type": "VALUATION",
         "trade_date": today - timedelta(days=5), "amount": 313900, "fd_reference": "FD30958",
         "annual_rate_pct": "7.25", "opening_date": opened,
         "maturity_date": opened + timedelta(days=730), "principal": 300000,
         "projected_maturity_value": 346350},
    ]
    _import(conn, config, "household_assets.csv", _csv(rows))


def add_bonds(conn: sqlite3.Connection, config: Config) -> None:
    """A government bond, and a gold bond held from issue until it matured."""
    today = today_ist()
    bond = {"account": "ZRD-MEERA-02", "institution": "Zerodha", "pan": MEERA, "kind": "equity",
            "isin": "IN0020200153", "name": "5.77% Government of India 2030"}
    gold = {"account": "ZRD-MEERA-02", "institution": "Zerodha", "pan": MEERA, "kind": "sgb",
            "isin": "IN0020180249", "ticker": "SGBOCT26",
            "name": "Sovereign Gold Bond 2018-19 Series II"}
    bought = weekday(today - timedelta(days=500))
    issued, matured = date(2018, 10, 23), date(2026, 10, 23)
    rows: list[dict[str, object]] = [
        {**bond, "event_type": "BUY", "trade_date": bought, "quantity": 2000, "price": "95.40",
         "amount": 190800},
        {**gold, "event_type": "SGB_ISSUE", "trade_date": issued, "quantity": 40, "price": 3146,
         "amount": 125840},
    ]
    for half in range(1, 17):
        paid = date(2018 + (half + 1) // 2, 4 if half % 2 else 10, 23)
        if paid <= today:
            rows.append({**gold, "event_type": "INTEREST", "trade_date": paid, "quantity": 40,
                         "price": "39.325", "amount": 1573})
    if matured <= today:
        rows.append({**gold, "event_type": "REDEMPTION", "trade_date": matured, "quantity": 40,
                     "price": 7690, "amount": 307600})
    _import(conn, config, "bonds.csv", _csv(rows))
    with write_tx(conn):
        _add_prices(conn, "IN0020200153", [(bought, "95.40"), (today, "98.15")])
        gold_end = min(matured, today)
        _add_prices(conn, "IN0020180249", [(issued, "3146"), (gold_end, "7690")])


def add_fund_transactions(conn: sqlite3.Connection, config: Config) -> None:
    """A Regular plan switched to Direct, and an income plan that pays out and reinvests."""
    today = today_ist()
    regular, direct = "INF000S01013", "INF000S01021"
    income = "INF000S01039"

    def fund(isin: str, name: str, folio: str) -> dict[str, object]:
        return {"account": folio, "institution": "Sample Mutual Fund", "pan": MEERA,
                "kind": "mutual_fund", "isin": isin, "name": name}

    old = fund(regular, "Sample Large Cap Fund - Regular Growth", "90011223/01")
    new = fund(direct, "Sample Large Cap Fund - Direct Growth", "90011223/01")
    payer = fund(income, "Sample Equity Income Fund - Direct IDCW", "90011223/02")
    bought, switched = today - timedelta(days=900), today - timedelta(days=130)
    rows: list[dict[str, object]] = [
        {**old, "event_type": "BUY", "trade_date": bought, "quantity": 5000, "price": "40.00",
         "amount": 200000},
        {**old, "event_type": "SWITCH_OUT", "trade_date": switched, "quantity": 5000,
         "price": "58.00", "amount": 290000},
        {**new, "event_type": "SWITCH_IN", "trade_date": switched, "quantity": 4640,
         "price": "62.50", "amount": 290000},
        {**payer, "event_type": "BUY", "trade_date": bought, "quantity": 6000, "price": "25.00",
         "amount": 150000},
        {**payer, "event_type": "DIVIDEND", "trade_date": today - timedelta(days=430),
         "quantity": 6000, "price": "1.20", "amount": 7200},
        {**payer, "event_type": "DIVIDEND_REINVEST", "trade_date": today - timedelta(days=65),
         "quantity": 250, "price": "32.40", "amount": 8100},
    ]
    _import(conn, config, "mutual_fund_transactions.csv", _csv(rows))
    with write_tx(conn):
        for isin, category, points in (
            (regular, "Large Cap Fund", [(bought, "40.00"), (switched, "58.00"), (today, "59.10")]),
            (direct, "Large Cap Fund", [(bought, "42.50"), (switched, "62.50"), (today, "63.90")]),
            (income, "Dividend Yield Fund", [(bought, "25.00"), (today, "33.10")]),
        ):
            _describe(conn, isin, amc="Sample Mutual Fund", category="Equity Scheme",
                      sub_category=category, plan_type="regular" if isin == regular else "direct",
                      option_type="idcw" if isin == income else "growth")
            _add_prices(conn, isin, points, source="amfi_nav")
        month = today.strftime("%Y-%m")
        _add_disclosure(conn, direct, {HDFC_BANK: "31", INFOSYS: "24", LARSEN: "22", AIRTEL: "18"}, month)
        _add_disclosure(conn, income, {INFOSYS: "35", SUN_PHARMA: "33", AIRTEL: "27"}, month)


def add_broker_orders(conn: sqlite3.Connection, config: Config) -> None:
    """A Groww order history read by its broker recipe: delivery, short-term and intraday trades."""
    today = today_ist()
    last_fy = _previous_fy_start(today)
    power, coal, motors = "INE245A01021", "INE522F01014", "INE066A01021"
    names = {power: ("Tata Power Company Ltd", "TATAPOWER"), coal: ("Coal India Ltd", "COALINDIA"),
             motors: ("Eicher Motors Ltd", "EICHERMOT")}
    power_bought = weekday(date(last_fy.year - 2, 6, 12))
    power_sold = weekday(date(last_fy.year, 11, 14))
    motors_bought = weekday(today - timedelta(days=230))
    motors_sold = weekday(today - timedelta(days=48))
    intraday = weekday(today - timedelta(days=75))
    orders = (
        (power, "BUY", 900, "198000.00", power_bought, "10:12:00", "Executed"),
        (power, "SELL", 700, "278600.00", power_sold, "14:05:00", "Executed"),
        (motors, "BUY", 60, "285000.00", motors_bought, "09:48:00", "Executed"),
        (motors, "SELL", 25, "137500.00", motors_sold, "11:20:00", "Executed"),
        (coal, "BUY", 400, "154000.00", intraday, "09:31:00", "Executed"),
        (coal, "SELL", 400, "156600.00", intraday, "15:02:00", "Executed"),
        (coal, "BUY", 100, "38000.00", intraday, "15:20:00", "Cancelled"),
    )
    lines = ["Stock name,Symbol,ISIN,Type,Quantity,Value,Exchange,Exchange Order Id,"
             "Execution date and time,Order status"]
    for number, (isin, side, quantity, value, day, at, status) in enumerate(orders, start=1):
        name, ticker = names[isin]
        lines.append(f"{name},{ticker},{isin},{side},{quantity},{value},NSE,GRW-SAMPLE-{number},"
                     f"{day:%d-%m-%Y} {at},{status}")
    _import(conn, config, "groww_order_history.csv", ("\n".join(lines) + "\n").encode(),
            pan=MEERA, recipe_id="groww_stocks_order_history")
    with write_tx(conn):
        _describe(conn, power, sector="Energy", market_cap="Large Cap", category="Equity")
        _describe(conn, motors, sector="Automobile", market_cap="Large Cap", category="Equity")
        _describe(conn, coal, sector="Energy", market_cap="Large Cap", category="Equity")
        _add_prices(conn, power, [(power_bought, "220"), (power_sold, "398"), (today, "412.50")])
        _add_prices(conn, motors, [(motors_bought, "4750"), (motors_sold, "5500"), (today, "5585")])
        _add_prices(conn, coal, [(intraday, "391.50"), (today, "396")])


def add_mapped_file(conn: sqlite3.Connection, config: Config) -> None:
    """A broker file Chavanni doesn't know, with its columns matched by hand and remembered."""
    today = today_ist()
    bought, sold = weekday(date(_previous_fy_start(today).year - 1, 7, 10)), weekday(
        today - timedelta(days=110)
    )
    isin, name = "INF204KC1402", "Nippon India Silver ETF"
    raw = (
        "Deal Date,Instrument,ISIN,Side,Units,Rate,Net Value\n"
        f"{bought:%d-%m-%Y},{name},{isin},Buy,3000,78.00,234000.00\n"
        f"{sold:%d-%m-%Y},{name},{isin},Sell,1200,109.00,130800.00\n"
    ).encode()
    filename = "smallbroker_deals.csv"
    mapping = dict(analyze_mapping(conn, raw, filename)["mapping"])
    mapping.update(date_order="dmy", kind="shares_etf", account_name="Small Broker")
    _import(conn, config, filename, raw, pan=AARAV, mapping=mapping)
    with write_tx(conn):
        _describe(conn, isin, ticker="SILVERBEES", exchange="NSE",
                  category="Exchange Traded Funds (ETFs)", sub_category="Silver ETF", sector="Silver")
        _add_prices(conn, isin, [(bought, "78"), (sold, "109"), (today, "112.40")])


# --- Entered by hand ----------------------------------------------------------------------------


def add_corporate_actions(conn: sqlite3.Connection, _config: Config) -> None:
    """A split, a demerger, shares moved between own demats, and a gift inside the family."""
    today = today_ist()
    last_fy = _previous_fy_start(today)
    alpha_bought = weekday(date(last_fy.year - 2, 7, 18))
    split_on = weekday(date(last_fy.year, 8, 14))
    alpha_sold = weekday(date(last_fy.year, 12, 10))
    foods_bought = weekday(date(last_fy.year - 1, 2, 12))
    demerged_on = weekday(date(last_fy.year, 10, 9))
    moved = weekday(today - timedelta(days=100))
    gifted = weekday(today - timedelta(days=85))
    with write_tx(conn):
        alpha = _add_instrument(
            conn, "equity", ALPHA_ISIN, "Sample Alpha Tools Ltd", ticker="SMPLALPHA", exchange="NSE",
            category="Equity", sector="Industrials", market_cap="Mid Cap",
        )
        foods = _add_instrument(
            conn, "equity", FOODS_ISIN, "Sample Foods Ltd", ticker="SMPLFOODS", exchange="NSE",
            category="Equity", sector="Consumer Staples", market_cap="Mid Cap",
        )
        hotels = _add_instrument(
            conn, "equity", HOTELS_ISIN, "Sample Hotels Ltd", ticker="SMPLHOTEL", exchange="NSE",
            category="Equity", sector="Consumer Discretionary", market_cap="Small Cap",
        )
        zerodha = _account(conn, AARAV, "ZRD-AARAV-01")
        second = _account(conn, AARAV, "HDFCSEC-AARAV-02", institution="HDFC Securities")
        meera = _account(conn, MEERA, "ZRD-MEERA-02")
        _add_event(conn, zerodha, alpha, "BUY", alpha_bought, "100", "2400.00", fees="120")
        _add_event(conn, zerodha, foods, "BUY", foods_bought, "300", "600.00", fees="90")
    create_action(conn, parse_draft(
        instrument_id=alpha, action_kind="SPLIT", ex_date=split_on.isoformat(),
        ratio_num="5", ratio_den="1",
    ))
    create_action(conn, parse_draft(
        instrument_id=foods, action_kind="DEMERGER", ex_date=demerged_on.isoformat(),
        ratio_num="1", ratio_den="2", retained_cost_pct="80", new_instrument_id=hotels,
    ))
    with write_tx(conn):
        _add_event(conn, zerodha, alpha, "SELL", alpha_sold, "250", "760.00", fees="95")
        _add_event(conn, zerodha, alpha, "TRANSFER_OUT", moved, "100", "0")
        _add_event(conn, second, alpha, "TRANSFER_IN", moved + timedelta(days=1), "100", "0",
                   detail={"cost_known": False, "acquired_known": False})
        gift: dict[str, object] = {"transfer_reason": "gift"}
        _add_event(conn, zerodha, foods, "TRANSFER_OUT", gifted, "100", "630.00", detail=gift)
        # A gift keeps the giver's cost and date: 80% of the ₹600.30 a share paid with charges.
        _add_event(
            conn, meera, foods, "TRANSFER_IN", gifted, "100", "480.24",
            detail={**gift, "cost_known": True, "acquired_known": True,
                    "original_acq_date": foods_bought.isoformat()},
        )
        _add_prices(conn, ALPHA_ISIN, [(alpha_bought, "2400"), (split_on - timedelta(days=1), "3600")])
        _add_prices(conn, ALPHA_ISIN, [(split_on, "722"), (alpha_sold, "760"), (today, "845")])
        _add_prices(conn, FOODS_ISIN, [(foods_bought, "600"), (demerged_on - timedelta(days=1), "700")])
        _add_prices(conn, FOODS_ISIN, [(demerged_on, "565"), (today, "648")])
        _add_prices(conn, HOTELS_ISIN, [(demerged_on, "270"), (today, "316")])


def add_nps_charge(conn: sqlite3.Connection, _config: Config) -> None:
    """A government-bond scheme beside the shares and corporate ones, and a yearly charge."""
    today = today_ist()
    bought = today - timedelta(days=390)
    pran = "110000000041"
    with write_tx(conn):
        record_nps_contribution(
            conn, pan=AARAV, pran=pran, tier="I", scheme_code="DEMOG001",
            pension_fund_manager="Suryodaya Pension Fund", asset_class="G",
            name="Suryodaya Pension Fund NPS Scheme G - Tier I", trade_date=bought,
            quantity=Decimal(1500), price=Decimal(28), amount=Decimal(42000), fees=Decimal(0),
            employee_amount="20000", employer_amount="20000", voluntary_amount="2000", now=_now(),
        )
        scheme = conn.execute("SELECT id FROM instruments WHERE ticker = 'DEMOG001'").fetchone()
        record_nps_charge(
            conn, pan=AARAV, pran=pran, instrument_id=int(scheme["id"]),
            trade_date=today - timedelta(days=95), units=Decimal("4.1200"), now=_now(),
        )
        for step in range(40):
            day = bought + timedelta(days=10 * step)
            nav = Decimal(28) + Decimal("0.065") * step
            conn.execute(
                "INSERT INTO prices (instrument_id, as_of, source, price, prev_close, currency) "
                "VALUES (?, ?, 'protean_nps_nav', ?, ?, 'INR')",
                (scheme["id"], day.isoformat(), f"{nav:.4f}", f"{nav - Decimal('0.0065'):.4f}"),
            )


def add_us_employee_shares(conn: sqlite3.Connection, _config: Config) -> None:
    """Meera's US shares over a full calendar year: ESPP, RSUs, dividends, tax withheld and sales.

    Schedule FA covers January to December of the year its financial year starts in, so the first
    sale falls in the last one that is over. The ordinary purchase is older than the ESPP ones and
    large enough for both sales, which are matched first-in, first-out.
    """
    today = today_ist()
    year = today.year - 1
    with write_tx(conn):
        cisco = _add_instrument(
            conn, "equity", "US17275R1023", "Cisco Systems Inc", ticker="CSCO", exchange="NASDAQ",
            currency="USD", metadata=json.dumps({"company_share": True}),
        )
        account = int(conn.execute(
            """
            INSERT INTO accounts (
                kind, institution, external_id, owner_pan, holding_pattern,
                owner_confirmed_at, status, created_at
            ) VALUES ('broker', 'E*TRADE', 'ETRADE-DEMO-02', ?, 'single', ?, 'active', ?)
            """,
            (MEERA, _now(), _now()),
        ).lastrowid)

        def add(event_type: str, day: date, quantity: str, price: str, **kwargs: Any) -> None:
            _add_event(conn, account, cisco, event_type, day, quantity, price, currency="USD", **kwargs)

        add("BUY", last_us_trading_day(date(year - 1, 11, 14)), "60", "54.00", fees="4.95")
        for day, market, paid, employer in (
            (date(year, 6, 30), "61.00", "51.85", "5111.80"),
            (date(year, 12, 31), "66.00", "56.10", "5544.00"),
        ):
            # As the E*TRADE import saves it: valued at the market price, with the price paid kept.
            add("BUY", last_us_trading_day(day), "30", market, detail={
                "plan_type": "ESPP", "purchased_qty": "30", "purchase_price": paid,
                "purchase_date_fmv": market, "discount_pct": "15",
                "employer_tax_inr_per_share": employer,
            })
        first_sale = last_us_trading_day(date(year, 9, 17))
        second_sale = max(last_us_trading_day(today - timedelta(days=20)), date(year + 1, 1, 1))
        while not is_us_trading_day(second_sale):
            second_sale += timedelta(days=1)
        add("SELL", first_sale, "20", "64.00", fees="4.95")
        if second_sale <= today:
            add("SELL", second_sale, "15", "70.50", fees="4.95")
        # The company kept 14 of 40 vested shares for salary tax; those shares were never received.
        vested = last_us_trading_day(date(year, 11, 17))
        add("RSU_VEST", vested, "26", "67.00", detail={
            "rsu_vest_key": f"demo:rsu:CSCO-{year}:1", "vested_shares": "40", "withheld_shares": "14",
            "salary_tax_withheld": "938.00", "grant_number": "G-DEMO-2",
            "vest_date": vested.isoformat(), "employer_tax_inr_per_share": "5621.30",
        })
        trades = ((date(year - 1, 11, 14), 60), (date(year, 6, 30), 30), (first_sale, -20),
                  (vested, 26), (date(year, 12, 31), 30), (second_sale, -15))
        for month, day in ((1, 22), (4, 23), (7, 23), (10, 22)):
            for paid_on in (date(year, month, day), date(year + 1, month, day)):
                if paid_on > today:
                    continue
                shares = sum(units for on, units in trades if on < paid_on)
                gross = Decimal(shares) * Decimal("0.42")
                add("DIVIDEND", last_us_trading_day(paid_on), str(shares), "0.42", detail={
                    "foreign_tax_withheld": str((gross / 4).quantize(Decimal("0.01"))),
                    "dividend_tax_date": last_us_trading_day(paid_on).isoformat(), "dividend_tax_country": "US",
                })
    this_fy, last_fy = indian_fy(today), indian_fy(_previous_fy_start(today))
    for fy in (this_fy, last_fy):
        set_tax_residency(conn, MEERA, fy, True)


# --- Inbox, plugins and status ------------------------------------------------------------------


def _enqueue(conn: sqlite3.Connection, **submission: Any) -> int:
    enqueue_statement(conn, **submission)
    return int(conn.execute("SELECT MAX(id) FROM review_items").fetchone()[0])


def add_inbox_examples(conn: sqlite3.Connection, config: Config) -> None:
    """A correction and a notice that wait, and one approved and one rejected item in the history."""
    today = today_ist()
    app = {"producer": "sample", "producer_label": "Sample broker app", "transcribed_by_agent": False}

    # The fund house counts one instalment more than it listed, so Reconcile has a mismatch.
    sip = "INF000S01047"
    fund = {"account": "90011223/03", "institution": "Sample Mutual Fund", "pan": MEERA,
            "kind": "mutual_fund", "isin": sip, "name": "Sample Flexi Cap Fund - Direct Growth"}
    first = today - timedelta(days=250)
    events, held = [], Decimal(0)
    for month in range(8):
        nav = Decimal("18.00") + Decimal("0.25") * month
        units = (Decimal(5000) / nav).quantize(Decimal("0.001"))
        held += units
        events.append({**fund, "event_type": "BUY", "quantity": str(units), "price": str(nav),
                       "trade_date": (first + timedelta(days=30 * month)).isoformat(),
                       "amount": "5000.00"})
    closing = {**fund, "as_of": (today - timedelta(days=4)).isoformat(),
               "reported_units": str(held + Decimal("250.000"))}
    approved = _enqueue(conn, title="SIPs and closing balance sent by a connected app", statement={
        "format": "statement-v1", "events": events, "snapshots": [closing]}, **app)
    preview = preview_review_item(conn, config, approved)
    approve_review_item(conn, config, approved, preview_revision=preview["preview_revision"])
    with write_tx(conn):
        _describe(conn, sip, amc="Sample Mutual Fund", category="Equity Scheme",
                  sub_category="Flexi Cap Fund", plan_type="direct", option_type="growth")
        _add_prices(conn, sip, [(first, "18.00"), (today, "20.10")], source="amfi_nav")
        _add_disclosure(conn, sip, {ICICI_BANK: "38", LARSEN: "30", SUN_PHARMA: "27"},
                        today.strftime("%Y-%m"))

    wrong = _enqueue(conn, title="Contract note with a wrong quantity", statement={
        "format": "statement-v1",
        "events": [{
            "account": "ZRD-AARAV-01", "institution": "Zerodha", "pan": AARAV, "kind": "equity",
            "exchange": "NSE", "event_type": "BUY", "isin": "INE481G01011", "ticker": "ULTRACEMCO",
            "trade_date": weekday(today - timedelta(days=28)).isoformat(),
            "name": "UltraTech Cement Ltd", "quantity": "80", "price": "11850.00",
            "amount": "948000.00", "fees": "47.00",
        }],
    }, **app)
    reject_review_item(conn, wrong, reason="80 shares, but the contract note says 8.")

    changes = []
    for ticker, amount, per_share in (("ITC", "17050.00", "7.75"), ("ICICIBANK", "6050.00", "11.00")):
        row = conn.execute(
            """
            SELECT le.* FROM ledger_events le
            JOIN instruments i ON i.id = le.instrument_id
            JOIN accounts a ON a.id = le.account_id
            WHERE i.ticker = ? AND a.owner_pan = ? AND le.event_type = 'DIVIDEND'
            """,
            (ticker, MEERA),
        ).fetchone()
        fields = ("event_type", "trade_date", "quantity", "price", "amount", "fees")
        changes.append({
            "op": "transaction_edit", "event_id": int(row["id"]),
            "expected": {name: str(row[name]) for name in fields},
            "changes": {"price": per_share, "amount": amount},
            "reason": "The bank statement shows this amount.",
        })
    enqueue_transaction_change_set(
        conn, changes=changes, producer="sample", producer_label="Sample AI app",
        title="Two dividends that don't match the bank statement",
    )


def add_corporate_action_notice(conn: sqlite3.Connection, _config: Config) -> None:
    """The exchange lists a demerger without its ratio, so only the owner can complete it."""
    ex_date = weekday(today_ist() - timedelta(days=6)).isoformat()
    with write_tx(conn):
        conn.execute(
            """
            INSERT INTO corporate_action_feed (
                source, exchange, trade_date, ex_date, record_date, symbol, series, isin,
                raw_purpose, event_category, source_file, source_url, fetched_at
            ) VALUES ('nse_pr_bc', 'NSE', ?, ?, ?, 'SMPLALPHA', 'EQ', ?, 'DEMERGER', 'demerger',
                      'sample data', '', ?)
            """,
            (ex_date, ex_date, ex_date, ALPHA_ISIN, _now()),
        )
    run_corporate_action_proposer(conn)


def add_goal_projection(conn: sqlite3.Connection, config: Config) -> None:
    ran = False
    try:
        update_plugin_settings(conn, config, "goal_projection", settings={
            "goal_name": "Retirement at 55", "target_amount_inr": "90000000", "years": 15,
            "monthly_sip_inr": "200000",
        })
        _plugin, outcome = toggle_plugin(conn, config, "goal_projection", enabled=True)
        ran = outcome is not None and outcome.ok
    finally:
        if not ran:
            toggle_plugin(conn, config, "goal_projection", enabled=False)


# Made-up yearly ratios (Regular, Direct) in percent for the sample funds, by ISIN.
_SAMPLE_EXPENSE_RATIOS = {
    "INF879O01027": ("1.33", "0.63"),
    "INF179K01XQ0": ("1.44", "0.76"),
    "INF789F01XA0": ("0.30", "0.18"),
    "INF109K01Z48": ("1.62", "0.98"),
    "INF769K01BI1": ("1.54", "0.56"),
    "INF174K01369": ("1.78", "0.71"),
    "INF846K01K35": ("1.62", "0.55"),
    "INF179KB1HK0": ("0.29", "0.20"),
    # The made-up funds of the other examples.
    "INF000S01021": ("1.65", "0.60"),
    "INF000S01039": ("1.90", "0.85"),
    "INF000S01047": ("1.70", "0.65"),
}


# Made-up exit-load terms, long enough to be shortened, for the fund that tax harvesting lists.
_SAMPLE_EXIT_LOADS = {
    "INF846K01K35": (
        "For each purchase of units, whether by lump sum, SIP or switch:\n"
        "- Redeemed or switched out within 12 months of allotment: up to 10% of the units can be "
        "taken out without any exit load.\n"
        "- Any units above that, within 12 months of allotment: 1.00% of the applicable NAV.\n"
        "- Redeemed or switched out after 12 months of allotment: Nil.\n"
        "Units are redeemed in the order they were allotted (first in, first out)."
    ),
}


def add_expense_ratios(conn: sqlite3.Connection, _config: Config) -> None:
    """Published expense ratios and exit-load terms for the sample funds, as sample data never
    downloads them."""
    now, dated = _now(), (today_ist() - timedelta(days=3)).isoformat()
    document_date = (today_ist() - timedelta(days=30)).isoformat()
    with write_tx(conn):
        conn.executemany(
            "INSERT INTO fund_expense_ratios "
            "(scheme_code, isin, ter_regular, ter_direct, ter_date, is_active, exit_load, "
            "exit_load_withheld, document_date, fetched_at) "
            "VALUES (?, ?, ?, ?, ?, 1, ?, 0, ?, ?)",
            [
                (
                    f"sample-{isin}", isin, regular, direct, dated,
                    _SAMPLE_EXIT_LOADS.get(isin), document_date, now,
                )
                for isin, (regular, direct) in _SAMPLE_EXPENSE_RATIOS.items()
            ],
        )


def add_job_runs(conn: sqlite3.Connection, _config: Config) -> None:
    """The runs that would have brought the public data already in the sample."""
    now, day = _now(), today_ist().isoformat()
    funds = conn.execute("SELECT COUNT(DISTINCT scheme_id) FROM mf_portfolio_holdings").fetchone()[0]
    with write_tx(conn):
        for job, summary in (
            ("sync-benchmark", {"data_date": day}),
            ("sync-mf-portfolios", {"schemes_updated": funds, "data_date": day}),
            ("sync-fund-costs", {"schemes_saved": len(_SAMPLE_EXPENSE_RATIOS), "data_date": day}),
        ):
            conn.execute(
                "INSERT INTO job_runs (job_name, status, started_at, finished_at, summary) "
                "VALUES (?, 'ok', ?, ?, ?)",
                (job, now, now, json.dumps(summary)),
            )


def add_alert_choices(conn: sqlite3.Connection, config: Config) -> None:
    """A limit on one holding's weight, and the old depository file's alert dismissed."""
    update_alert_rule(conn, "holding_concentration", enabled=True, severity="info",
                      config={"max_pct": "8", "scope": "family"})
    evaluate_alert_rules(conn, config)
    for alert in list_alerts(conn)["alerts"]:
        if alert["rule_id"] == "statement_stale":
            dismiss_alert(conn, int(alert["id"]))
