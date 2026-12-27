"""A split that changed the ISIN is looked for after an import, and only proposed."""

from __future__ import annotations

import io
import re
import threading
import zipfile
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.extensions.corporate_action_proposer import run_corporate_action_proposer
from chavanni.core.feeds import corporate_actions_nse, immediate, missed_isin_changes
from chavanni.core.feeds.corporate_actions_nse import sync_nse_corporate_actions
from chavanni.core.feeds.missed_isin_changes import (
    find_missed_isin_changes,
    possible_missed_changes,
)
from chavanni.core.feeds.nse_bhavcopy import parse_bhavcopy_csv
from chavanni.core.jobs import JobAlreadyRunning, run_corporate_actions_backfill_job
from chavanni.core.ledger.engine import compute_holdings, compute_unmatched_sales, load_ledger
from chavanni.core.review_queue import (
    approve_review_item,
    get_review_item,
    list_review_items,
    preview_review_item,
)
from chavanni.core.settings import set_app_settings

OLD, NEW = "INE814H01011", "INE814H01029"
SPLIT_DAY = date(2025, 9, 22)
MONTHS = "JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split()


class Nse:
    """NSE's daily files for shares that split 5:1, as {symbol: [(first day, ISIN), ...]}."""

    def __init__(self) -> None:
        self.shares: dict[str, list[tuple[date, str]]] = {
            "ADANIPOWER": [(date(2000, 1, 1), OLD), (SPLIT_DAY, NEW)]
        }
        self.not_traded: set[date] = set()
        self.no_file: set[date] = set()
        self.failing: set[date] = set()
        self.failing_actions: set[date] = set()
        self.no_actions_file: set[date] = set()
        self.second_series: dict[date, str] = {}
        self.announces = True
        # Until January 2023 the price split a day or more before the ISIN changed.
        self.ex_days_before = 0
        self.requests: list[tuple[str, date]] = []

    def isin(self, symbol: str, day: date) -> str:
        return [isin for start, isin in self.shares[symbol] if start <= day][-1]

    def handle(self, req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        if m := re.search(r"/PR(\d\d)(\d\d)(\d\d)\.zip", url):
            day = date(2000 + int(m[3]), int(m[2]), int(m[1]))
            self.requests.append(("actions", day))
            if day in self.no_actions_file:
                return httpx.Response(404)
            if day in self.failing_actions:
                return httpx.Response(503)
            rows = [
                f"EQ,{symbol},{start:%d/%m/%Y},{ex_date:%d/%m/%Y},FVSPLT FRM RS 10 TO RS 2"
                for symbol, isins in self.shares.items()
                for start, _isin in isins[1:]
                for ex_date in [start - timedelta(days=self.ex_days_before)]
                if self.announces and 0 <= (ex_date - day).days <= 7
            ]
            return self._zip("bc.csv", ["SERIES,SYMBOL,RECORD_DT,EX_DT,PURPOSE", *rows])
        if m := re.search(r"_0_0_0_(\d{4})(\d\d)(\d\d)_F", url):
            day = date(int(m[1]), int(m[2]), int(m[3]))
            assert day >= date(2024, 1, 1)
            head, shown = "TradDt,TckrSymb,SctySrs,ISIN,ClsPric,PrvsClsgPric", day.isoformat()
        else:
            m = re.search(r"/(\d{4})/([A-Z]{3})/cm(\d\d)\2\1bhav\.csv\.zip", url)
            assert m is not None, url
            day = date(int(m[1]), MONTHS.index(m[2]) + 1, int(m[3]))
            assert day < date(2024, 1, 1)
            head, shown = "TIMESTAMP,SYMBOL,SERIES,ISIN,CLOSE,PREVCLOSE", f"{m[3]}-{m[2]}-{m[1]}"
        self.requests.append(("prices", day))
        if day in self.failing:
            return httpx.Response(503)
        if day in self.no_file:
            return httpx.Response(404)
        rows = [f"{shown},OTHER,EQ,INE999A01011,10,10"]
        if day not in self.not_traded:
            rows += [f"{shown},{s},EQ,{self.isin(s, day)},100,100" for s in self.shares]
        if day in self.second_series:
            rows.append(f"{shown},ADANIPOWER,BE,{self.second_series[day]},100,100")
        return self._zip("bhav.csv", [head, *rows])

    @staticmethod
    def _zip(name: str, lines: list[str]) -> httpx.Response:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(name, "\n".join(lines) + "\n")
        return httpx.Response(200, content=buf.getvalue())


class Case:
    def __init__(self, tmp_path: Path) -> None:
        self.cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
        self.cfg.ensure_dirs()
        migrate(self.cfg.db_path, backup=False)
        self.conn = connect_rw(self.cfg.db_path)
        self.nse = Nse()
        self.stop = threading.Event()
        with write_tx(self.conn):
            self.conn.execute(
                "INSERT INTO pans (pan, pan_id, label, is_primary, created_at) "
                "VALUES ('ABCDE1234F', 'p_ABCDE', 'Owner', 1, '2026-01-01')"
            )
            self.account = self.conn.execute(
                "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
                "VALUES ('demat', 'Zerodha', 'EXT', 'ABCDE1234F', '2026-01-01')"
            ).lastrowid

    def trade(self, kind: str, isin: str, day: str, qty: int, price: int, symbol="ADANIPOWER") -> None:
        with write_tx(self.conn):
            self.conn.execute(
                "INSERT OR IGNORE INTO instruments (kind, isin, ticker, exchange, name, currency) "
                "VALUES ('equity', ?, ?, 'NSE', ?, 'INR')",
                (isin, symbol, symbol),
            )
            self.conn.execute(
                """
                INSERT INTO ledger_events (account_id, instrument_id, event_type, trade_date, quantity,
                    price, amount, fees, source_kind, dedup_key, created_at)
                SELECT ?, id, ?, ?, ?, ?, ?, '0', 'manual', ?, '2026-01-01' FROM instruments WHERE isin = ?
                """,
                (self.account, kind, day, str(qty), str(price), str(qty * price),
                 f"{kind}{isin}{day}", isin),
            )

    def split_trades(self, bought="2024-06-10", sold="2025-11-14") -> None:
        self.trade("BUY", OLD, bought, 10, 500)
        self.trade("SELL", NEW, sold, 5, 120)

    def look(self) -> list[tuple[str, date]]:
        """Run once and return only this run's requests."""
        self.nse.requests.clear()
        find_missed_isin_changes(
            self.cfg,
            stop=self.stop,
            transport=httpx.MockTransport(self.nse.handle),
            lock_retry_seconds=0.001,
            max_lock_retries=2,
        )
        return list(self.nse.requests)

    def proposed(self) -> list[list[str]]:
        return [
            [op["action_kind"] for op in get_review_item(self.conn, i["id"])["options"][0]["operations"]]
            for i in list_review_items(self.conn, state="pending")["items"]
        ]


BOTH = [["SPLIT", "ISIN_CHANGE"]]


@pytest.fixture
def case(tmp_path: Path):
    c = Case(tmp_path)
    yield c
    c.conn.close()


@pytest.mark.parametrize(
    ("split_day", "bought", "sold"),
    [
        (SPLIT_DAY, "2024-06-10", "2025-11-14"),
        # From before NSE's present file layout, and across the day it changed.
        (date(2022, 6, 15), "2021-03-10", "2022-11-14"),
        (date(2024, 1, 1), "2021-03-10", "2025-11-14"),
    ],
)
def test_a_missed_split_reaches_the_inbox_and_matches_the_sale(case, split_day, bought, sold) -> None:
    case.nse.shares["ADANIPOWER"][1] = (split_day, NEW)
    case.split_trades(bought, sold)
    requests = case.look()
    assert len(requests) < 40
    assert case.proposed() == BOTH
    assert case.conn.execute("SELECT count(*) FROM corporate_actions").fetchone()[0] == 0

    [item] = list_review_items(case.conn, state="pending")["items"]
    preview = preview_review_item(case.conn, case.cfg, item["id"])
    approve_review_item(case.conn, case.cfg, item["id"], preview_revision=preview["preview_revision"])
    ledger = load_ledger(case.conn)
    [holding] = compute_holdings(ledger)
    assert (holding.isin, holding.units, holding.cost_basis) == (NEW, Decimal("45"), Decimal("4500"))
    assert compute_unmatched_sales(ledger) == []
    assert case.look() == []


@pytest.mark.parametrize("last_old_trade", ["2021-06-10", "2022-07-28"])
def test_an_isin_that_changed_on_the_record_date_after_the_split(case, last_old_trade) -> None:
    # As NSE did for Tata Steel: ex-date Thursday 28 Jul 2022, record date and new ISIN on Friday.
    case.nse.shares["ADANIPOWER"][1] = (date(2022, 7, 29), NEW)
    case.nse.ex_days_before = 1
    case.trade("BUY", OLD, "2021-06-10", 10, 500)
    if last_old_trade != "2021-06-10":
        case.trade("SELL", OLD, last_old_trade, 1, 120)
    case.trade("SELL", NEW, "2023-06-14", 5, 120)
    case.look()
    assert case.proposed() == BOTH
    assert case.look() == []
    row = case.conn.execute("SELECT ex_date, isin, new_isin FROM corporate_action_feed").fetchall()
    assert [tuple(r) for r in row] == [("2022-07-28", OLD, NEW)]


def test_a_found_split_still_waiting_is_not_looked_for_again(case) -> None:
    case.split_trades()
    case.look()
    assert case.look() == []


def test_holidays_and_days_without_the_share_are_not_answers(case) -> None:
    case.split_trades()
    case.nse.no_file = {date(2025, 9, 19), date(2025, 3, 3)}
    case.nse.not_traded = {date(2025, 9, 23), date(2025, 9, 24), date(2025, 6, 12)}
    # Two ISINs on one day can't say which one the share had.
    case.nse.second_series = {date(2025, 9, 25): OLD, date(2024, 6, 10): NEW}
    case.look()
    assert case.proposed() == BOTH


def _third_isin(case: Case) -> None:
    case.nse.shares["ADANIPOWER"].insert(1, (date(2024, 12, 2), "INE814H01037"))


def _suspended(case: Case) -> None:
    case.nse.not_traded = {SPLIT_DAY - timedelta(days=n) for n in range(150)}


def _other_isin_when_bought(case: Case) -> None:
    case.nse.shares["ADANIPOWER"][0] = (date(2000, 1, 1), "INE814H01003")


def _not_announced(case: Case) -> None:
    case.nse.announces = False


def _renamed(case: Case) -> None:
    case.nse.shares = {"NEWNAME": case.nse.shares["ADANIPOWER"]}


@pytest.mark.parametrize(
    "change", [_third_isin, _suspended, _other_isin_when_bought, _not_announced, _renamed]
)
def test_an_unclear_change_proposes_nothing_and_is_not_asked_again(case, change) -> None:
    case.split_trades()
    change(case)
    assert 0 < len(case.look()) < missed_isin_changes.MAX_REQUESTS
    assert case.proposed() == []
    assert case.look() == []


def test_only_one_older_isin_of_the_same_company_in_the_same_account_counts(case) -> None:
    # Another company's share with the ticker, then two possible older ISINs.
    case.trade("BUY", "INE111A01011", "2024-06-10", 10, 500)
    case.trade("SELL", NEW, "2025-11-14", 5, 120)
    assert possible_missed_changes(case.conn) == []
    case.trade("BUY", OLD, "2024-06-10", 10, 500)
    assert [c.old_isin for c in possible_missed_changes(case.conn)] == [OLD]
    case.trade("BUY", "INE814H01003", "2024-06-10", 10, 500)
    assert possible_missed_changes(case.conn) == []


@pytest.mark.parametrize("day", [date(2024, 6, 10), SPLIT_DAY])
def test_a_failed_download_is_tried_again(case, day) -> None:
    case.split_trades()
    case.nse.failing = {day}
    case.look()
    assert case.proposed() == []
    case.nse.failing.clear()
    case.look()
    assert case.proposed() == BOTH


def test_a_failed_announcement_does_not_leave_half_a_proposal(case) -> None:
    case.split_trades()
    case.nse.failing_actions = {SPLIT_DAY}
    case.look()
    assert case.proposed() == []
    case.nse.failing_actions.clear()
    case.look()
    assert case.proposed() == BOTH


def test_a_missing_announcement_file_does_not_leave_half_a_proposal(case) -> None:
    case.split_trades()
    case.nse.no_actions_file = {SPLIT_DAY}
    case.look()
    assert case.proposed() == []
    assert case.look() == []


def test_the_daily_sync_completes_a_split_once_the_record_date_comes(case, monkeypatch) -> None:
    case.nse.shares["ADANIPOWER"][1] = (date(2022, 7, 29), NEW)
    case.nse.ex_days_before = 1
    case.trade("BUY", OLD, "2021-06-10", 10, 500)
    for day, proposed in ((28, [["SPLIT"]]), (29, BOTH)):
        today = date(2022, 7, day)
        monkeypatch.setattr(corporate_actions_nse, "today_ist", lambda today=today: today)
        with httpx.Client(transport=httpx.MockTransport(case.nse.handle)) as http:
            sync_nse_corporate_actions(case.conn, http, as_of=today)
        run_corporate_action_proposer(case.conn)
        assert case.proposed() == proposed


def test_two_isins_on_the_day_of_the_split_propose_nothing(case) -> None:
    case.split_trades()
    case.nse.shares["ADANIPOWER"][1:] = [
        (SPLIT_DAY, "INE814H01037"),
        (SPLIT_DAY + timedelta(days=1), NEW),
    ]
    case.nse.second_series = {SPLIT_DAY: NEW}
    case.look()
    assert case.proposed() == []


def test_requests_stop_once_the_sync_is_turned_off(case, monkeypatch) -> None:
    case.split_trades()
    handle = case.nse.handle

    def turn_off_then_answer(req: httpx.Request) -> httpx.Response:
        set_app_settings(case.conn, {"sched_sync_corporate_actions_enabled": "false"})
        return handle(req)

    monkeypatch.setattr(case.nse, "handle", turn_off_then_answer)
    assert len(case.look()) == 1


def test_a_sale_too_recent_for_nses_files_is_tried_again(case, monkeypatch) -> None:
    monkeypatch.setattr(missed_isin_changes, "today_ist", lambda: date(2025, 11, 14))
    case.split_trades()
    case.nse.no_file = {date(2025, 11, 14)}
    case.look()
    assert case.proposed() == []
    monkeypatch.undo()
    case.look()
    assert case.proposed() == BOTH


def test_shares_in_one_run_share_the_files_and_the_request_limit(case, monkeypatch) -> None:
    case.split_trades()
    for n in range(2):
        isins = (f"INE11{n}A01011", f"INE11{n}A01029")
        case.nse.shares[f"SHARE{n}"] = [(date(2000, 1, 1), isins[0]), (SPLIT_DAY, isins[1])]
        case.trade("BUY", isins[0], "2024-06-10", 10, 500, symbol=f"SHARE{n}")
        case.trade("SELL", isins[1], "2025-11-14", 5, 120, symbol=f"SHARE{n}")
    # One share alone needs about 30.
    assert len(case.look()) < 40
    assert case.proposed() == BOTH * 3

    monkeypatch.setattr(missed_isin_changes, "MAX_REQUESTS", 5)
    case.nse.shares["LATER"] = [(date(2000, 1, 1), "INE222A01011"), (date(2025, 3, 5), "INE222A01029")]
    case.trade("BUY", "INE222A01011", "2024-06-10", 10, 500, symbol="LATER")
    case.trade("SELL", "INE222A01029", "2025-11-14", 5, 120, symbol="LATER")
    assert len(case.look()) == 5
    monkeypatch.undo()
    case.look()
    assert len(case.proposed()) == 4


@pytest.mark.parametrize("setting", ["sched_sync_corporate_actions_enabled", "builtin_ca_proposer_enabled"])
def test_nothing_is_requested_when_turned_off(case, setting) -> None:
    case.split_trades()
    set_app_settings(case.conn, {setting: "false"})
    assert case.look() == []


def test_nothing_is_requested_for_sample_data_or_once_stopped(case, monkeypatch) -> None:
    case.split_trades()
    case.stop.set()
    assert case.look() == []
    case.stop.clear()
    monkeypatch.setattr("chavanni.core.data_mode.read_active_mode", lambda _cfg: "sample")
    assert case.look() == []


def test_a_busy_sync_is_waited_for_and_then_left_for_the_next_import(case, monkeypatch) -> None:
    case.split_trades()
    busy = 2

    def job(*args, **kwargs):
        nonlocal busy
        if busy:
            busy -= 1
            raise JobAlreadyRunning("Job 'sync-corporate-actions' is already running.")
        return run_corporate_actions_backfill_job(*args, **kwargs)

    monkeypatch.setattr("chavanni.core.jobs.run_corporate_actions_backfill_job", job)
    case.look()
    assert case.proposed() == BOTH

    case.conn.execute("DELETE FROM corporate_action_feed")
    busy = 3
    case.look()
    assert not case.conn.execute("SELECT 1 FROM corporate_action_feed").fetchone()
    assert case.look()


@pytest.mark.parametrize(
    ("sync_on", "outcome", "looks"),
    [(True, None, True), (True, ValueError("BSE failed"), True), (False, None, False),
     (True, RuntimeError("Job is already running."), False)],
)
def test_the_import_catchup_looks_only_after_a_finished_sync(
    case, monkeypatch, sync_on, outcome, looks
) -> None:
    case.split_trades()
    with write_tx(case.conn):
        case.conn.execute(
            """
            INSERT INTO corporate_action_feed (source, exchange, trade_date, ex_date, symbol, isin,
                raw_purpose, event_category, source_file, source_url, fetched_at)
            VALUES ('nse_pr_bc', 'NSE', '2025-01-01', '2025-01-01', 'X', 'INE999A01011', 'BONUS 1:1',
                'bonus', 'f', 'u', '2025-01-01')
            """
        )
    set_app_settings(case.conn, {"sched_sync_corporate_actions_enabled": str(sync_on).lower()})
    order: list[str] = []
    monkeypatch.setattr(immediate, "_CA_MAX_LOCK_RETRIES", 0)
    monkeypatch.setattr(immediate, "find_missed_isin_changes", lambda *_a, **_k: order.append("look"))

    def run(_cfg, job_name: str) -> None:
        order.append(job_name)
        if outcome is not None:
            raise outcome

    thread = immediate.schedule_corporate_action_catchup(case.cfg, case.conn, runner=run)
    assert thread is not None
    thread.join(timeout=5)
    first = "sync-corporate-actions" if sync_on else "propose-corporate-actions"
    assert order == ([first, "look"] if looks else [first])


def test_the_price_file_layout_from_before_2024_is_read() -> None:
    [row] = parse_bhavcopy_csv(
        "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN,\n"
        "20MICRONS,EQ,72.5,79.2,72.5,73.05,72.85,72.85,261213,19786423.5,15-JUN-2022,3854,INE144J01027,\n"
    )
    assert (row.trade_date, row.symbol, row.series, row.isin) == (
        date(2022, 6, 15), "20MICRONS", "EQ", "INE144J01027",
    )
    assert (row.close_price, row.prev_close) == (Decimal("73.05"), Decimal("72.85"))
