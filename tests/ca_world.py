"""A small made-up ledger for the corporate action tests (issue #25)."""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient

from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw, write_tx
from chavanni.core.db.migrate import migrate
from chavanni.core.ledger.engine import load_ledger, replay_lots
from chavanni.core.pans import pan_ids
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name

PAN_A = "QQQQQ1111Q"  # allow-listed made-up sample PANs
PAN_B = "ABCDE1234F"


class World:
    """A temporary database with two PANs, one demat account each, and helpers to add rows."""

    def __init__(self, tmp_path: Path) -> None:
        cfg = Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")
        cfg.ensure_dirs()
        migrate(cfg.db_path)
        self.cfg = cfg
        self.conn: sqlite3.Connection = connect_rw(cfg.db_path)
        self._n = 0
        with write_tx(self.conn):
            for pan, label in ((PAN_A, "A"), (PAN_B, "B")):
                self.conn.execute(
                    "INSERT INTO pans (pan, label, is_primary, created_at) VALUES (?, ?, ?, '2026-01-01')",
                    (pan, label, 1 if pan == PAN_A else 0),
                )
        self.acc_a = self.account(PAN_A, "A1")
        self.acc_b = self.account(PAN_B, "B1")

    def account(self, pan: str, ext: str) -> int:
        with write_tx(self.conn):
            return int(
                self.conn.execute(
                    "INSERT INTO accounts (kind, institution, external_id, owner_pan, created_at) "
                    "VALUES ('demat', 'Example Broking', ?, ?, '2026-01-01')",
                    (ext, pan),
                ).lastrowid
            )

    def instrument(self, kind: str = "equity", name: str = "Alpha Ltd", isin: str = "INE000A01011") -> int:
        with write_tx(self.conn):
            return int(
                self.conn.execute(
                    "INSERT INTO instruments (kind, isin, name) VALUES (?, ?, ?)", (kind, isin, name)
                ).lastrowid
            )

    def event(
        self,
        acc: int,
        inst: int,
        kind: str,
        on: str,
        qty: str,
        amount: str,
        fees: str = "0",
        detail: dict | None = None,
    ) -> int:
        self._n += 1
        with write_tx(self.conn):
            return int(
                self.conn.execute(
                    """
                    INSERT INTO ledger_events (
                        event_type, account_id, instrument_id, trade_date, quantity, price, amount,
                        fees, source_kind, dedup_key, detail, created_at
                    ) VALUES (?, ?, ?, ?, ?, '0', ?, ?, 'manual', ?, ?, '2026-01-01')
                    """,
                    (kind, acc, inst, on, qty, amount, fees, f"e{self._n}", json.dumps(detail or {})),
                ).lastrowid
            )

    def buy(self, acc: int, inst: int, on: str, qty: str, amount: str) -> int:
        return self.event(acc, inst, "BUY", on, qty, amount)

    def sell(self, acc: int, inst: int, on: str, qty: str, amount: str) -> int:
        return self.event(acc, inst, "SELL", on, qty, amount)

    def action(
        self,
        inst: int,
        kind: str,
        ex: str,
        num: str,
        den: str,
        allotment: str | None = None,
    ) -> int:
        with write_tx(self.conn):
            return int(
                self.conn.execute(
                    """
                    INSERT INTO corporate_actions (
                        instrument_id, action_kind, ex_date, allotment_date, ratio_num, ratio_den,
                        source, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 'manual', '2026-01-01')
                    """,
                    (inst, kind, ex, allotment, num, den),
                ).lastrowid
            )

    def price(self, inst: int, px: str, on: str = "2026-12-09") -> None:
        with write_tx(self.conn):
            self.conn.execute(
                "INSERT INTO prices (instrument_id, as_of, source, price) VALUES (?, ?, 'nse_bhavcopy', ?)",
                (inst, on, px),
            )

    def client(self) -> TestClient:
        sess = create_session(self.conn, scope="full")
        client = TestClient(create_app(self.cfg), base_url="https://localhost")
        client.cookies.set(session_cookie_name(self.cfg), sess.session_id)
        return client

    def pan_id(self, pan: str) -> str:
        return pan_ids(self.conn)[pan]

    def lots(self, inst: int, acc: int | None = None) -> list:
        rep = replay_lots(load_ledger(self.conn, as_of=date(2026, 12, 10)))
        return [
            lot
            for lot in rep.open_lots
            if lot.instrument_id == inst and (acc is None or lot.account_id == acc)
        ]

    def replay(self, as_of: date = date(2026, 12, 10)):
        return replay_lots(load_ledger(self.conn, as_of=as_of))
