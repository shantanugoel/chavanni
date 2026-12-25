"""Row fingerprints for remembered conflict skips and re-reading an import (issue #37)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

from chavanni.core.ingest.models import ParsedEvent, _norm_dec

# Made up anew each time a file is read (the id that pairs the two rows of an NPS scheme change),
# so it says nothing about whether two rows are the same.
GENERATED_DETAIL_KEYS = frozenset(
    {"change_id", "_row_index", "_order_key", "kept_both_conflict_origin"}
)


def _detail_text(detail: Any) -> str:
    if isinstance(detail, str):
        try:
            detail = json.loads(detail or "{}")
        except (json.JSONDecodeError, TypeError):
            detail = {}
    if not isinstance(detail, dict):
        detail = {}
    detail = {k: v for k, v in detail.items() if k not in GENERATED_DETAIL_KEYS}
    return json.dumps(detail, sort_keys=True, separators=(",", ":"), default=str)


def _fmt(value: object) -> str:
    try:
        return _norm_dec(Decimal(str(value)))
    except Exception:  # noqa: BLE001 - malformed stored text stays comparable as text
        return str(value)


def event_fields(ev: ParsedEvent) -> dict[str, str]:
    return {
        "event_type": ev.event_type,
        "trade_date": ev.trade_date.isoformat(),
        "settle_date": ev.settle_date.isoformat() if ev.settle_date else "",
        "quantity": _fmt(ev.quantity),
        "price": _fmt(ev.price),
        "amount": _fmt(ev.amount),
        "fees": _fmt(ev.fees),
        "currency": ev.currency,
        "detail": _detail_text(ev.detail),
    }


def ledger_fields(row: sqlite3.Row) -> dict[str, str]:
    return {
        "event_type": str(row["event_type"]),
        "trade_date": str(row["trade_date"]),
        "settle_date": str(row["settle_date"] or ""),
        "quantity": _fmt(row["quantity"]),
        "price": _fmt(row["price"]),
        "amount": _fmt(row["amount"]),
        "fees": _fmt(row["fees"]),
        "currency": str(row["currency"]),
        "detail": _detail_text(row["detail"]),
    }


def _change_id(ev: ParsedEvent) -> str:
    detail = ev.detail if isinstance(ev.detail, dict) else {}
    if not detail.get("nps_scheme_change"):
        return ""
    return str(detail.get("change_id") or "").strip()


def parsed_event_partners(events: list[ParsedEvent]) -> dict[int, tuple[ParsedEvent, ...]]:
    """Map each NPS scheme change row to all the other rows of that change."""
    groups: dict[str, list[ParsedEvent]] = {}
    for ev in events:
        cid = _change_id(ev)
        if cid:
            groups.setdefault(cid, []).append(ev)
    return {
        id(ev): tuple(other for other in group if other is not ev)
        for group in groups.values()
        for ev in group
    }


def _incoming_partner_payload(partner: ParsedEvent) -> dict[str, str]:
    return {
        "account_key": partner.account_key,
        "instrument_key": (partner.instrument_key or "").strip().upper(),
        **event_fields(partner),
    }


def _ledger_partner_payload(row: sqlite3.Row) -> dict[str, str]:
    return {
        "instrument_id": str(int(row["instrument_id"])),
        "account_id": str(int(row["account_id"])),
        **ledger_fields(row),
    }


def _fingerprint(payload: dict[str, Any], partners: list[dict[str, str]]) -> str:
    if len(partners) == 1:
        # Existing saved conflict decisions use the singular key and an object, not a list.
        payload["partner"] = partners[0]
    elif partners:
        payload["partners"] = sorted(partners, key=lambda row: sorted(row.items()))
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def incoming_fingerprint(ev: ParsedEvent, *, partners: Sequence[ParsedEvent] = ()) -> str:
    """Fingerprint of one incoming row: changes when any economic field or detail changes.

    Include the other rows' content instead of the random change_id, so a swapped
    partner is not mistaken for the same change.
    """
    payload = {
        "instrument_key": (ev.instrument_key or "").strip().upper(),
        "occurrence_index": int(ev.occurrence_index),
        **event_fields(ev),
    }
    return _fingerprint(payload, [_incoming_partner_payload(p) for p in partners])


def ledger_fingerprint(row: sqlite3.Row, *, partners: Sequence[sqlite3.Row] = ()) -> str:
    """Fingerprint of one active ledger row (content, owner, origin)."""
    payload = {
        "instrument_id": int(row["instrument_id"]),
        "account_id": int(row["account_id"]),
        "origin": row["origin"],
        **ledger_fields(row),
    }
    return _fingerprint(payload, [_ledger_partner_payload(p) for p in partners])


def active_ledger_row(conn: sqlite3.Connection, event_id: int) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT le.* FROM ledger_events le
        WHERE le.id = ? AND le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
        """,
        (event_id,),
    ).fetchone()


def active_change_partners(conn: sqlite3.Connection, row: sqlite3.Row) -> list[sqlite3.Row]:
    try:
        detail = json.loads(str(row["detail"] or "{}"))
    except (json.JSONDecodeError, TypeError):
        return []
    if not isinstance(detail, dict) or not detail.get("nps_scheme_change"):
        return []
    cid = str(detail.get("change_id") or "").strip()
    if not cid:
        return []
    return conn.execute(
        """
        SELECT le.* FROM ledger_events le
        WHERE le.id != ?
          AND le.event_type != 'REVERSAL'
          AND NOT EXISTS (
              SELECT 1 FROM ledger_events rev
              WHERE rev.event_type = 'REVERSAL' AND rev.related_event_id = le.id
          )
          AND json_extract(le.detail, '$.nps_scheme_change') = 1
          AND json_extract(le.detail, '$.change_id') = ?
        ORDER BY le.id
        """,
        (int(row["id"]), cid),
    ).fetchall()


def active_ledger_fingerprint(conn: sqlite3.Connection, event_id: int) -> tuple[str, str | None] | None:
    row = active_ledger_row(conn, event_id)
    if row is None:
        return None
    return ledger_fingerprint(row, partners=active_change_partners(conn, row)), row["origin"]


def event_matches_ledger_row(
    ev: ParsedEvent,
    row: sqlite3.Row,
    *,
    instrument_id: int | None,
    account_id: int | None,
) -> bool:
    """Whether an incoming row is the same row (unchanged) as an active ledger row."""
    if instrument_id is not None and int(row["instrument_id"]) != int(instrument_id):
        return False
    if account_id is not None and int(row["account_id"]) != int(account_id):
        return False
    return event_fields(ev) == ledger_fields(row)


__all__ = [
    "active_change_partners",
    "active_ledger_fingerprint",
    "active_ledger_row",
    "event_fields",
    "event_matches_ledger_row",
    "incoming_fingerprint",
    "ledger_fields",
    "ledger_fingerprint",
    "parsed_event_partners",
]
