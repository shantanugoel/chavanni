"""Links between instruments for an ISIN change (issue #26).

A link is one row, `old_instrument_id -> new_instrument_id`. It moves nothing: ledger rows,
snapshots, prices, classifications and actions stay with the instrument they were stored under.
`load_ledger()` resolves linked instruments when reading, so the survivor is the one instrument
every holder, feed, importer and screen sees. This module is the one place that knows how links
work; other code calls these helpers instead of reading the table itself.
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass

ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[A-Z0-9]$", re.ASCII)


def clean_isin(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip().upper()
    return text or None


def valid_isin_format(value: str) -> bool:
    return bool(ISIN_RE.match(value))


def valid_isin_check_digit(value: str) -> bool:
    """True for a 12-character ISIN with a correct ISO 6166 (Luhn) check digit."""
    code = (value or "").strip().upper()
    if not valid_isin_format(code):
        return False
    digits = "".join(str(int(ch, 36)) for ch in code)
    total = 0
    for pos, ch in enumerate(reversed(digits)):
        n = int(ch) * (2 if pos % 2 else 1)
        total += n // 10 + n % 10
    return total % 10 == 0


@dataclass(frozen=True, slots=True)
class LinkResolution:
    """Active links resolved once for a read: each stored id -> its surviving id and group."""

    canonical: dict[int, int]
    groups: dict[int, tuple[int, ...]]
    edges: dict[int, int]

    def survivor(self, instrument_id: int) -> int:
        return self.canonical.get(int(instrument_id), int(instrument_id))

    def group_of(self, instrument_id: int) -> tuple[int, ...]:
        return self.groups.get(self.survivor(instrument_id), (int(instrument_id),))


def active_link_rows(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT id, old_instrument_id, new_instrument_id, action_id, changed_on, source,
               created_at, undone_at
        FROM instrument_links
        WHERE undone_at IS NULL
        ORDER BY id
        """
    ).fetchall()


def link_resolution(conn: sqlite3.Connection) -> LinkResolution:
    """Resolve all active links in one query: old/new chains end at their surviving instrument."""
    edges: dict[int, int] = {}
    for r in active_link_rows(conn):
        old_id = int(r["old_instrument_id"])
        new_id = int(r["new_instrument_id"])
        if old_id != new_id and old_id not in edges:
            edges[old_id] = new_id
    nodes: set[int] = set(edges) | set(edges.values())
    # Include isolated nodes that appear in instrument rows only when needed; canonical() adds self.
    canonical: dict[int, int] = {}
    groups_members: dict[int, list[int]] = defaultdict(list)
    for node in sorted(nodes):
        current = node
        seen: set[int] = set()
        while current in edges and current not in seen:
            seen.add(current)
            current = edges[current]
        if current in seen:
            # A damaged database with a circle: keep the smallest id as the reading survivor and
            # let the replay refuse the circle with a message (never crash a read).
            current = min(seen)
        canonical[node] = current
        groups_members[current].append(node)
    # A cycle member whose walk landed on min(seen) must all map to that same node.
    for node in list(canonical):
        target = canonical[node]
        canonical[node] = canonical.get(target, target)
    nodes2 = set(edges) | set(edges.values())
    groups: dict[int, tuple[int, ...]] = {}
    for survivor in set(canonical.values()):
        members = sorted(i for i in nodes2 if canonical.get(i, i) == survivor)
        if survivor not in members:
            members.append(survivor)
            members.sort()
        groups[survivor] = tuple(members)
    for node in nodes2:
        canonical.setdefault(node, node)
        groups.setdefault(node, (node,))
    return LinkResolution(canonical=canonical, groups=groups, edges=edges)


def link_closes_share_action_circle(
    conn: sqlite3.Connection, old_id: int, new_id: int
) -> bool:
    """Whether linking old to new would make a merger/demerger circle through any links."""
    resolution = link_resolution(conn)
    old_node = resolution.survivor(int(old_id))
    new_node = resolution.survivor(int(new_id))
    if old_node == new_node:
        return True
    edges: dict[int, set[int]] = defaultdict(set)
    for r in conn.execute(
        "SELECT instrument_id, new_instrument_id FROM corporate_actions "
        "WHERE action_kind IN ('MERGER', 'DEMERGER') "
        "AND new_instrument_id IS NOT NULL AND retired_at IS NULL"
    ):
        src = resolution.survivor(int(r["instrument_id"]))
        dst = resolution.survivor(int(r["new_instrument_id"]))
        if src != dst:
            edges[src].add(dst)

    def reaches(start: int, target: int) -> bool:
        seen: set[int] = set()
        stack = [start]
        while stack:
            cur = stack.pop()
            if cur == target:
                return True
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(edges.get(cur, ()))
        return False

    return reaches(old_node, new_node) or reaches(new_node, old_node)


def stored_instrument_on_date(
    conn: sqlite3.Connection, instrument_id: int, on_date: object
) -> int:
    """The stored instrument whose ISIN the share had on `on_date` (31-Jan-2018 value, B3)."""
    from datetime import date

    ref = on_date if isinstance(on_date, date) else date.fromisoformat(str(on_date))
    links: list[tuple[int, int, date]] = []
    for r in active_link_rows(conn):
        try:
            changed = date.fromisoformat(str(r["changed_on"])[:10])
        except ValueError:
            continue
        links.append((int(r["old_instrument_id"]), int(r["new_instrument_id"]), changed))
    current = int(instrument_id)
    for _ in range(len(links) + 2):
        moved = False
        for old_id, new_id, changed in links:
            if new_id == current and changed > ref:
                current = old_id
                moved = True
                break
        if moved:
            continue
        for old_id, new_id, changed in links:
            if old_id == current and changed <= ref:
                current = new_id
                moved = True
                break
        if not moved:
            break
    return current


def canonical_instrument_id(conn: sqlite3.Connection, instrument_id: int) -> int:


    """Follow active ISIN links from `instrument_id` to the surviving instrument."""
    current = int(instrument_id)
    seen: set[int] = set()
    while current not in seen:
        seen.add(current)
        row = conn.execute(
            "SELECT new_instrument_id FROM instrument_links "
            "WHERE old_instrument_id = ? AND undone_at IS NULL ORDER BY id DESC LIMIT 1",
            (current,),
        ).fetchone()
        if row is None:
            return current
        nxt = int(row["new_instrument_id"])
        if nxt == current:
            return current
        current = nxt
    # Damaged circle: choose the smallest id seen so the read is deterministic.
    return min(seen)


def instrument_group_ids(conn: sqlite3.Connection, instrument_id: int) -> tuple[int, ...]:
    """Every stored instrument id that is read as the same instrument as `instrument_id`."""
    survivor = canonical_instrument_id(conn, int(instrument_id))
    rows = conn.execute(
        """
        SELECT old_instrument_id AS iid FROM instrument_links WHERE undone_at IS NULL
        UNION
        SELECT new_instrument_id AS iid FROM instrument_links WHERE undone_at IS NULL
        """
    ).fetchall()
    # Resolve each candidate through the same helper (small local table).
    ids = {int(r[0]) for r in rows}
    members = {
        iid for iid in ids | {survivor}
        if canonical_instrument_id(conn, iid) == survivor
    }
    members.add(survivor)
    return tuple(sorted(members))


def stored_instrument_row_by_isin(
    conn: sqlite3.Connection, isin: str | None
) -> sqlite3.Row | None:
    """The instrument row a file's ISIN was stored under (exact ISIN, indexed lookup)."""
    code = clean_isin(isin)
    if not code:
        return None
    return conn.execute("SELECT * FROM instruments WHERE isin = ?", (code,)).fetchone()


def resolve_isin_row(conn: sqlite3.Connection, isin: str | None) -> sqlite3.Row | None:
    """The surviving instrument row an ISIN belongs to (current or old ISIN of a link)."""
    row = stored_instrument_row_by_isin(conn, isin)
    if row is None:
        return None
    survivor = canonical_instrument_id(conn, int(row["id"]))
    if survivor == int(row["id"]):
        return row
    return conn.execute("SELECT * FROM instruments WHERE id = ?", (survivor,)).fetchone()


def resolve_isin_id(conn: sqlite3.Connection, isin: str | None) -> int | None:
    row = resolve_isin_row(conn, isin)
    return int(row["id"]) if row is not None else None


def isin_map(conn: sqlite3.Connection) -> dict[str, sqlite3.Row]:
    """Every ISIN in the catalogue -> its surviving instrument row (old ISINs included)."""
    resolution = link_resolution(conn)
    rows = conn.execute(
        "SELECT * FROM instruments WHERE isin IS NOT NULL AND trim(isin) != '' ORDER BY id"
    ).fetchall()
    by_id = {int(r["id"]): r for r in rows}
    out: dict[str, sqlite3.Row] = {}
    for r in rows:
        code = clean_isin(r["isin"])
        if not code:
            continue
        survivor = resolution.survivor(int(r["id"]))
        inst = by_id.get(survivor)
        if inst is None:
            inst = conn.execute("SELECT * FROM instruments WHERE id = ?", (survivor,)).fetchone()
        if inst is not None:
            out[code] = inst
    return out


def instruments_with_isin(conn: sqlite3.Connection, isin: str) -> list[int]:
    row = resolve_isin_row(conn, isin)
    if row is None:
        return []
    return list(instrument_group_ids(conn, int(row["id"])))


def would_close_link_circle(conn: sqlite3.Connection, old_id: int, new_id: int) -> bool:
    """Whether adding old -> new would join instruments already linked, or close a circle."""
    old_id, new_id = int(old_id), int(new_id)
    if old_id == new_id:
        return True
    reach: dict[int, int] = {}
    for r in active_link_rows(conn):
        o, n = int(r["old_instrument_id"]), int(r["new_instrument_id"])
        if o != n and o not in reach:
            reach[o] = n
    # Existing outgoing link from the old instrument would branch; refuse as already linked.
    if old_id in reach:
        return True
    seen: set[int] = set()
    current = new_id
    while current not in seen:
        seen.add(current)
        if current == old_id:
            return True
        if current not in reach:
            return False
        current = reach[current]
    return False


def statement_blocks_link(
    conn: sqlite3.Connection, old_id: int, new_id: int
) -> str | None:
    """Refuse a link when any statement lists both shares with units, on one date or in one file.

    Returns a sentence naming the statement, or None.
    """
    old_group = set(instrument_group_ids(conn, int(old_id)))
    new_group = set(instrument_group_ids(conn, int(new_id)))
    all_ids = sorted(old_group | new_group)
    raw = conn.execute(
        f"""
        SELECT s.import_file_id, s.instrument_id, s.as_of, s.reported_units,
               f.filename, a.owner_pan, a.id AS account_id, a.institution, a.external_id
        FROM statement_snapshots s
        JOIN import_files f ON f.id = s.import_file_id
        LEFT JOIN accounts a ON a.id = s.account_id
        WHERE s.instrument_id IN ({','.join('?' for _ in all_ids)})
          AND f.status = 'committed'
          AND CAST(s.reported_units AS REAL) > 0
        ORDER BY s.as_of, s.id
        """,
        tuple(all_ids),
    ).fetchall()
    files_seen: dict[int, set[int]] = defaultdict(set)
    names: dict[int, str] = {}
    for r in raw:
        iid = int(r["instrument_id"])
        side = old_id if iid in old_group else new_id
        files_seen[int(r["import_file_id"])].add(int(side))
        names[int(r["import_file_id"])] = str(r["filename"] or f"import #{r['import_file_id']}")
    for fid, seen in files_seen.items():
        if int(old_id) in seen and int(new_id) in seen:
            return f"statement {names[fid]} lists both shares with units"
    # Same date for the same person/account, even from separate statement files.
    old_rows = [r for r in raw if int(r["instrument_id"]) in old_group]
    new_rows = [r for r in raw if int(r["instrument_id"]) in new_group]
    for o in old_rows:
        for n in new_rows:
            if o["as_of"] != n["as_of"]:
                continue
            same_account = int(o["account_id"]) == int(n["account_id"])
            same_pan = (
                o["owner_pan"] is not None
                and n["owner_pan"] is not None
                and o["owner_pan"] == n["owner_pan"]
            )
            if same_account or same_pan:
                label = str(o["filename"] or names.get(int(o["import_file_id"]), "a statement"))
                other = str(n["filename"] or names.get(int(n["import_file_id"]), "a statement"))
                where = label if label == other else f"{label} and {other}"
                return f"statements {where} list both shares with units on {o['as_of']}"
    return None
