"""Sample data shows one example of each thing an empty app has nothing to show for."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from chavanni.core import clock, seed_demo
from chavanni.core.data_mode import ensure_sample_database
from chavanni.core.db.connect import connect_rw
from chavanni.core.extensions import plugins
from chavanni.core.extensions.wasm_runner import WasmSandboxError
from chavanni.core.review_queue import (
    approve_review_item,
    list_review_items,
    preview_review_item,
    undo_review_item,
)
from tests.support.app import fresh_config as _real


def _count(conn, table: str, where: str = "1") -> int:
    return int(conn.execute(f"SELECT COUNT(*) FROM {table} WHERE {where}").fetchone()[0])


# A weekday, and a Sunday at the start of a financial year.
@pytest.mark.parametrize("day", [date(2026, 12, 24), date(2027, 4, 4)])
def test_the_examples_can_be_tried_and_undone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, day: date
) -> None:
    monkeypatch.setattr(clock, "now_utc", lambda: datetime(day.year, day.month, day.day, 6, tzinfo=UTC))
    cfg = ensure_sample_database(_real(tmp_path), fresh=True)
    conn = connect_rw(cfg.db_path)
    try:
        items = list_review_items(conn)["items"]
        assert sorted(item["kind"] for item in items) == ["change_set", "statement"]
        events = _count(conn, "ledger_events")
        for item in items:
            preview = preview_review_item(conn, cfg, item["id"])
            if item["kind"] == "change_set":
                change = preview["change_set_preview"]
                assert change["can_apply"] and not change["warnings"], change
            else:
                statement = preview["statement_preview"]
                assert [row.status for row in statement.diff_events] == ["new", "new"]
                assert not statement.blocking_warnings
            approve_review_item(conn, cfg, item["id"], preview_revision=preview["preview_revision"])
        assert _count(conn, "ledger_events") > events
        for item in reversed(items):
            undo_review_item(conn, item["id"])
        assert _count(conn, "review_items", "state = 'undone'") == 2

        assert _count(conn, "plugin_cards") == 1
        assert _count(conn, "plugin_state", "enabled = 1 AND last_run_status != 'ok'") == 0
        assert _count(conn, "alerts") >= 1
        assert _count(conn, "alert_deliveries") == 0
        assert _count(conn, "instruments", "kind = 'fixed_deposit'") == 1
    finally:
        conn.close()


def test_a_real_ledger_never_gets_the_examples(tmp_path: Path) -> None:
    cfg = _real(tmp_path)
    ensure_sample_database(cfg, fresh=True)
    conn = connect_rw(cfg.db_path)
    try:
        assert _count(conn, "ledger_events") == 0
        seed_demo.seed_demo_data(conn)  # `chavanni seed-demo` writes here
        with pytest.raises(ValueError):
            seed_demo.add_sample_examples(conn, cfg)
        for table in ("review_items", "alerts", "plugin_cards"):
            assert _count(conn, table) == 0, table
        assert _count(conn, "plugin_state", "enabled = 1") == 0
    finally:
        conn.close()


@pytest.mark.parametrize("error", [WasmSandboxError("It took too long."), OSError("No more processes.")])
def test_sample_data_opens_without_a_plugin_that_cannot_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def broken(**_kwargs: object) -> None:
        raise error

    monkeypatch.setattr(plugins, "run_wasm_plugin", broken)
    cfg = ensure_sample_database(_real(tmp_path), fresh=True)
    conn = connect_rw(cfg.db_path)
    try:
        assert _count(conn, "plugin_state", "enabled = 1") == 0
        assert len(list_review_items(conn)["items"]) == 2
        assert _count(conn, "alerts") >= 1
    finally:
        conn.close()
