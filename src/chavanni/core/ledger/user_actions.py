"""What the user did to the ledger, saved so an undo can do it again (`user_actions`).

Every place that changes a row for the user (edit, delete, remove an instrument, add by hand)
writes one record here in the same transaction. An undo of an import replays the surviving imports
and these records, in the order they happened; it never works out what the user did from the
reversals and copies in the ledger, and it adds no records of its own.

The row an action was made on is described by what the row is (`describe_row`), never by its id:
an undo can put a row back with a new id, and the replayed ledger has ids of its own. The same
description decides, in an undo, whether a row of the live ledger and a row of the replay are
the same row (`row_identity`).

Each record, and each saved import (`import_commits`), carries a checksum over everything that
decides how an undo uses it, so a damaged record is found before it is used or skipped.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from chavanni.core.ledger.settlement import _VOLATILE_DETAIL_KEYS

ACTION_KINDS = ("edit", "delete", "remove", "add")

# What a row is, apart from where it came from: the file and the id are not part of it, and neither
# is anything in `detail` (a mark, a link to another row). A row two imports share is one row.
_IDENTITY_FIELDS = (
    "account_id",
    "instrument_id",
    "source_kind",
    "event_type",
    "trade_date",
    "quantity",
    "price",
    "amount",
    "fees",
    "currency",
)
# The columns an added row is saved with, to put it back as it was.
_ADDED_ROW_FIELDS = (
    *_IDENTITY_FIELDS,
    "settle_date",
    "dedup_key",
    "occurrence_index",
    "detail",
    "created_at",
)


def describe_row(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    """The row as a user sees it: values, account, instrument and source, never ids of rows.

    A row made by an edit has no stable key (each edit makes a new one), so it has none here.
    """
    described = {name: row[name] for name in _IDENTITY_FIELDS}
    described["dedup_key"] = None if row["source_kind"] == "manual_edit" else row["dedup_key"]
    return described


def identity_of(described: dict[str, Any]) -> tuple[object, ...]:
    return tuple(sorted(described.items()))


def row_identity(row: sqlite3.Row | dict[str, Any]) -> tuple[object, ...]:
    """Two rows with this identity are the same row, whichever ledger or file holds them."""
    return identity_of(describe_row(row))


def detail_of_row(text: object) -> dict[str, Any]:
    """The part of a row's `detail` that belongs to the row (not marks, links or ids)."""
    try:
        detail = json.loads(str(text or "{}"))
    except json.JSONDecodeError:
        return {}
    if not isinstance(detail, dict):
        return {}
    return {k: v for k, v in detail.items() if k not in _VOLATILE_DETAIL_KEYS}


def record_checksum(*parts: object) -> str:
    """One checksum over every field of a saved record that an undo relies on."""
    text = "\x1f".join(str(p) for p in parts)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def content_checksum(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def commit_checksum(seq: int, import_file_id: int, instruments: str, content_sha: str) -> str:
    return record_checksum("commit", seq, import_file_id, instruments, content_sha)


def action_checksum(seq: int, after_commit: int, kind: str, instrument_id: int, content_sha: str) -> str:
    return record_checksum("action", seq, after_commit, kind, instrument_id, content_sha)


def next_seq(conn: sqlite3.Connection, table: str) -> int:
    """The number the next row of an AUTOINCREMENT table gets (numbers never repeat)."""
    return int(
        conn.execute(
            "SELECT COALESCE((SELECT seq FROM sqlite_sequence WHERE name = ?), 0) + 1", (table,)
        ).fetchone()[0]
    )


def commits_so_far(conn: sqlite3.Connection) -> int:
    """The highest `import_commits` number ever used, even if its import was undone since."""
    return next_seq(conn, "import_commits") - 1


def record_user_action(
    conn: sqlite3.Connection, kind: str, instrument_id: int, content: dict[str, Any]
) -> None:
    """Save one user action, inside the transaction that does it.

    It is placed after the last import saved so far (`import_commits` numbers never repeat, so
    that is the highest number ever used, even if its import was undone since).
    """
    assert kind in ACTION_KINDS
    text = json.dumps(content, sort_keys=True)
    sha = content_checksum(text)
    after = commits_so_far(conn)
    seq = next_seq(conn, "user_actions")
    conn.execute(
        "INSERT INTO user_actions (seq, after_commit, kind, instrument_id, content, content_sha, checksum) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            seq,
            after,
            kind,
            instrument_id,
            text,
            sha,
            action_checksum(seq, after, kind, instrument_id, sha),
        ),
    )


def replaced_files(conn: sqlite3.Connection, row: sqlite3.Row) -> list[int]:
    """The files whose same row this row's file took the place of when it was last committed.

    A file that replaced a row holds its own version, and a change to that version goes with the
    file: if the file is undone, the row it replaced comes back as it was.
    """
    if row["import_file_id"] is None:
        return []
    return sorted(
        {
            int(r[0])
            for r in conn.execute(
                """
                SELECT old.import_file_id
                FROM ledger_events rev
                JOIN ledger_events old ON old.id = rev.related_event_id
                WHERE rev.event_type = 'REVERSAL'
                  AND json_extract(rev.detail, '$.replaced_by_import_file_id') = ?
                  AND rev.id > COALESCE((SELECT json_extract(summary, '$.ledger_id_floor')
                                         FROM import_files WHERE id = ?), 0)
                  AND old.account_id = ? AND old.dedup_key = ?
                  AND old.import_file_id IS NOT NULL
                """,
                (row["import_file_id"], row["import_file_id"], row["account_id"], row["dedup_key"]),
            )
        }
    )


def record_row_action(
    conn: sqlite3.Connection, kind: str, row: sqlite3.Row, **args: object
) -> None:
    """Save an edit or a delete of one row: the row as described, and what was done to it."""
    record_user_action(
        conn,
        kind,
        int(row["instrument_id"]),
        {"row": describe_row(row), "args": args, "replaces": replaced_files(conn, row)},
    )


def record_added_row(conn: sqlite3.Connection, row: sqlite3.Row) -> None:
    """Save a row the user entered by hand, whole, so an undo can put it back as it was."""
    record_user_action(
        conn,
        "add",
        int(row["instrument_id"]),
        {"row": {name: row[name] for name in _ADDED_ROW_FIELDS}},
    )
