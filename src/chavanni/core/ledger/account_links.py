"""Which demat account a broker account settles into (issue #154).

One function answers the question for replay, Data Health, Settings, MCP and API:
a. the person's stored choice (`account_links`, one row per broker account);
b. else proven by the files: the broker's trades appearing in exactly one demat's depository rows
   (the existing settlement matching; a contradiction proves nothing);
c. else, if the person has only one demat in all records, that demat (as before #154);
d. else unknown.

Proven and single-demat links are worked out when needed and never stored.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from chavanni.core.account_labels import account_label as format_account_label
from chavanni.core.ledger.models import Account, Ledger
from chavanni.core.ledger.quality import folio_covers, is_unnumbered_folio
from chavanni.core.ledger.settlement import (
    DEPOSITORY_ACCOUNT_KINDS,
    POOLED_INSTRUMENT_KINDS,
    match_live_events,
)

LINK_UNVERIFIED_REASON = (
    "This sale may have used shares from another demat. Choose the demat of {broker} in Settings."
)


def account_role(acc: Account) -> str:
    """Demat statement account, broker, numbered folio or folio without a number."""
    if acc.kind == "mf_folio":
        return "unnumbered_folio" if is_unnumbered_folio(acc.external_id) else "numbered_folio"
    if acc.kind == "broker":
        return "broker"
    if acc.kind == "demat":
        inst = (acc.institution or "").strip().upper()
        if inst in ("CDSL", "NSDL"):
            return "demat"
        return "broker"
    if acc.kind == "nps":
        return "nps"
    return "broker"


def account_role_of_fields(kind: str, institution: str | None, external_id: str | None = None) -> str:
    """Role from stored account columns (also used by archive validation)."""
    if kind == "mf_folio":
        return "unnumbered_folio" if is_unnumbered_folio(external_id or "") else "numbered_folio"
    if kind == "broker":
        return "broker"
    if kind == "demat":
        inst = (institution or "").strip().upper()
        return "demat" if inst in ("CDSL", "NSDL") else "broker"
    if kind == "nps":
        return "nps"
    return "broker"


def _live(acc: Account | None) -> bool:
    return acc is not None and acc.status == "active" and acc.superseded_by is None


def _account_key(acc: Account) -> tuple[object, ...]:
    return (acc.kind, acc.institution, acc.external_id, acc.id)


@dataclass(frozen=True, slots=True)
class LinkInfo:
    """What the app knows about a broker account's demat."""

    account_id: int
    demat_id: int | None
    source: str | None  # "user" | "files" | "only" | None
    possible_demats: tuple[int, ...] = ()

    @property
    def known(self) -> bool:
        return self.demat_id is not None

    @property
    def unknown(self) -> bool:
        return self.demat_id is None and len(self.possible_demats) > 1


class AccountLinks:
    """Link resolution for one ledger, optionally with replay-forced assignments."""

    def __init__(
        self,
        ledger: Ledger,
        forced: Mapping[int, int | None] | None = None,
    ) -> None:
        self.ledger = ledger
        self.forced = dict(forced) if forced else {}
        self._proven: dict[int, int] | None = None
        self._demats: dict[str, tuple[int, ...]] | None = None
        self._info: dict[int, LinkInfo] = {}

    def _demats_for(self, pan: str | None) -> tuple[int, ...]:
        if not pan:
            return ()
        if self._demats is None:
            grouped: dict[str, list[Account]] = defaultdict(list)
            for acc in self.ledger.accounts.values():
                if acc.owner_pan and account_role(acc) == "demat" and _live(acc):
                    grouped[acc.owner_pan].append(acc)
            self._demats = {
                owner: tuple(a.id for a in sorted(accs, key=_account_key))
                for owner, accs in grouped.items()
            }
        return self._demats.get(pan, ())

    def _proven_links(self) -> dict[int, int]:
        if self._proven is not None:
            return self._proven
        accounts = self.ledger.accounts
        source_map = self.ledger.memo.get("_source_events")
        events = (
            list(source_map.values())
            if isinstance(source_map, Mapping) and source_map
            else [ev for ev in self.ledger.events if ev.event_type != "REVERSAL"]
        )
        by_id = {ev.id: ev for ev in events}
        matches = self.ledger.memo.get("_settlement_matches")
        if not isinstance(matches, Mapping):
            matches = match_live_events(events, accounts)
        appearances: dict[int, set[int]] = defaultdict(set)
        unique: dict[int, set[int]] = defaultdict(set)
        for match in matches.values():
            if match.settled <= 0:
                continue
            row_ev = by_id.get(match.row.key)
            if row_ev is None:
                continue
            row_acc = accounts.get(row_ev.account_id)
            if (
                not _live(row_acc)
                or row_acc is None
                or account_role(row_acc) != "demat"
                or not row_acc.owner_pan
            ):
                continue
            demat_id = row_acc.id
            for alloc in match.allocations:
                brokers: set[int] = set()
                for ref in alloc.refs:
                    trade_ev = by_id.get(ref)
                    if trade_ev is None:
                        continue
                    trade_acc = accounts.get(trade_ev.account_id)
                    if (
                        not _live(trade_acc)
                        or trade_acc is None
                        or account_role(trade_acc) != "broker"
                        or trade_acc.owner_pan != row_acc.owner_pan
                    ):
                        continue
                    brokers.add(trade_acc.id)
                for broker_id in brokers:
                    appearances[broker_id].add(demat_id)
                    if len(brokers) == 1:
                        unique[broker_id].add(demat_id)
        proven: dict[int, int] = {}
        for broker_id, demats in appearances.items():
            if len(demats) == 1:
                only = next(iter(demats))
                if only in unique.get(broker_id, set()):
                    proven[broker_id] = only
        self._proven = proven
        return proven

    def _stored(self, broker: Account) -> int | None:
        target = self.ledger.account_links.get(broker.id)
        if target is None:
            return None
        demat = self.ledger.accounts.get(target)
        if (
            not _live(demat)
            or demat is None
            or account_role(demat) != "demat"
            or not broker.owner_pan
            or demat.owner_pan != broker.owner_pan
        ):
            return None
        return demat.id

    def info(self, account_id: int) -> LinkInfo:
        cached = self._info.get(account_id)
        if cached is not None:
            return cached
        acc = self.ledger.accounts.get(account_id)
        if (
            acc is None
            or not _live(acc)
            or account_role(acc) != "broker"
            or not acc.owner_pan
        ):
            info = LinkInfo(account_id, None, None, ())
            self._info[account_id] = info
            return info
        candidates = self._demats_for(acc.owner_pan)
        if account_id in self.forced:
            value = self.forced[account_id]
            if value is not None and value in candidates:
                info = LinkInfo(account_id, value, "user", (value,))
            else:
                info = LinkInfo(account_id, None, None, candidates)
            self._info[account_id] = info
            return info
        chosen = self._stored(acc)
        if chosen is not None:
            info = LinkInfo(account_id, chosen, "user", (chosen,))
        elif (proven := self._proven_links().get(account_id)) is not None:
            info = LinkInfo(account_id, proven, "files", (proven,))
        elif len(candidates) == 1:
            info = LinkInfo(account_id, candidates[0], "only", candidates)
        else:
            info = LinkInfo(account_id, None, None, candidates)
        self._info[account_id] = info
        return info

    def demat_of(self, account_id: int) -> int | None:
        acc = self.ledger.accounts.get(account_id)
        if acc is not None and account_role(acc) == "demat" and _live(acc):
            return acc.id
        return self.info(account_id).demat_id

    def source(self, account_id: int) -> str | None:
        return self.info(account_id).source

    def possible_demats(self, account_id: int) -> tuple[int, ...]:
        acc = self.ledger.accounts.get(account_id)
        if acc is None or account_role(acc) != "broker" or not acc.owner_pan:
            return ()
        return self.info(account_id).possible_demats or self._demats_for(acc.owner_pan)

    def same_demat(
        self,
        one: int,
        two: int,
        *,
        instrument_kind: str | None = None,
    ) -> bool:
        """Whether two accounts are one demat queue (or covering folios)."""
        if one == two:
            return True
        first = self.ledger.accounts.get(one)
        second = self.ledger.accounts.get(two)
        if first is None or second is None:
            return False
        roles = {account_role(first), account_role(second)}
        if roles <= {"numbered_folio", "unnumbered_folio"}:
            return folio_covers(first.external_id, second.external_id) or folio_covers(
                second.external_id, first.external_id
            )
        if instrument_kind is not None and instrument_kind not in POOLED_INSTRUMENT_KINDS:
            return False
        if (
            not first.owner_pan
            or first.owner_pan != second.owner_pan
            or not _live(first)
            or not _live(second)
            or not roles <= {"broker", "demat"}
            or first.kind not in DEPOSITORY_ACCOUNT_KINDS
            or second.kind not in DEPOSITORY_ACCOUNT_KINDS
        ):
            return False
        if roles == {"demat"}:
            return False  # different demat accounts are never one queue
        d1 = first.id if account_role(first) == "demat" else self.demat_of(first.id)
        d2 = second.id if account_role(second) == "demat" else self.demat_of(second.id)
        return d1 is not None and d1 == d2

    def broker_for_unverified_sale(self, account_id: int) -> int | None:
        """The unlinked broker whose demat choice can affect a sale in `account_id`."""
        acc = self.ledger.accounts.get(account_id)
        if acc is None or not acc.owner_pan:
            return None
        if account_role(acc) == "broker":
            info = self.info(account_id)
            if info.unknown:
                return account_id
        # A sale in a demat (or a linked broker) may be using an unlinked broker of the same person
        # that could settle into this account.
        for other in sorted(self.ledger.accounts.values(), key=_account_key):
            if (
                other.id != account_id
                and _live(other)
                and account_role(other) == "broker"
                and other.owner_pan == acc.owner_pan
                and self.info(other.id).unknown
                and acc.id in self.info(other.id).possible_demats
            ):
                return other.id
        if account_role(acc) == "broker":
            info = self.info(account_id)
            if info.demat_id is None and info.possible_demats:
                return account_id
        return None

    def reason_for(self, broker_id: int) -> str:
        acc = self.ledger.accounts.get(broker_id)
        label = (
            format_account_label(acc.institution, acc.external_id, acc.kind)
            if acc is not None
            else f"account {broker_id}"
        )
        return "Not verified: " + LINK_UNVERIFIED_REASON.format(broker=label)

    def label(self, account_id: int) -> str:
        acc = self.ledger.accounts.get(account_id)
        if acc is None:
            return ""
        return format_account_label(acc.institution, acc.external_id, acc.kind)


def account_links(
    ledger: Ledger,
    *,
    forced: Mapping[int, int | None] | None = None,
    use_cache: bool = True,
) -> AccountLinks:
    """The one link resolver for a ledger (cached when no replay assignment is forced)."""
    if forced is None and use_cache:
        cached = ledger.memo.get("_account_links")
        if isinstance(cached, AccountLinks) and cached.ledger is ledger:
            return cached
        links = AccountLinks(ledger)
        ledger.memo["_account_links"] = links
        return links
    return AccountLinks(ledger, forced)


def set_account_link(
    conn: sqlite3.Connection,
    account_id: int,
    holds_in_account_id: int | None,
) -> dict[str, object]:
    """Store, replace or remove one broker account's demat choice, recorded as a user action."""
    from chavanni.core.db.connect import write_tx
    from chavanni.core.ledger.user_actions import record_user_action

    broker = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
    if broker is None:
        raise ValueError("Account not found.")
    if broker["status"] != "active" or broker["superseded_by"] is not None:
        raise ValueError("Only an active broker account can be linked.")
    if account_role_of_fields(broker["kind"], broker["institution"], broker["external_id"]) != "broker":
        raise ValueError("Only a broker account can settle into a demat account.")
    owner = broker["owner_pan"]
    if not owner:
        raise ValueError("Give the broker account an owner PAN before linking it.")
    target = None
    if holds_in_account_id is not None:
        target = conn.execute(
            "SELECT * FROM accounts WHERE id = ?", (int(holds_in_account_id),)
        ).fetchone()
        if target is None:
            raise ValueError("Demat account not found.")
        if target["status"] != "active" or target["superseded_by"] is not None:
            raise ValueError("Only an active demat account can be linked.")
        if (
            account_role_of_fields(target["kind"], target["institution"], target["external_id"])
            != "demat"
        ):
            raise ValueError("A broker account can only be linked to a demat account.")
        if target["owner_pan"] != owner:
            raise ValueError("Only accounts of the same holder can be linked.")
    now = datetime.now(UTC).isoformat()
    with write_tx(conn):
        conn.execute("DELETE FROM account_links WHERE account_id = ?", (int(account_id),))
        if target is not None:
            conn.execute(
                "INSERT INTO account_links (account_id, holds_in_account_id, created_at) "
                "VALUES (?, ?, ?)",
                (int(account_id), int(target["id"]), now),
            )
        record_user_action(
            conn,
            "link",
            None,
            {"account_id": int(account_id), "holds_in_account_id": None if target is None else int(target["id"])},
        )
    return {
        "account_id": int(account_id),
        "holds_in_account_id": None if target is None else int(target["id"]),
    }
